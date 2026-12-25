"""Blocking contracts against one disposable Home Assistant Core instance.

This script is CI-only. It bootstraps a temporary administrator in the
throwaway container, never prints its credentials, and exercises the project
clients rather than the deployed Home Assistant environment.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.clients import (  # noqa: E402
    HomeAssistantRestClient,
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.clients.paths import rest_path  # noqa: E402
from ha_mcp_engineering.clients.ha_mcp_endpoint import (  # noqa: E402
    EXPECTED_SELECTOR_SUFFIX,
    STRICT_FULL_SELECTOR_RELEASES,
)
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from harness_routes import harness_request  # noqa: E402
from harness_send import harness_url, register_lane_origin  # noqa: E402
import lane_failure_diagnostics as lane_diagnostics  # noqa: E402
from lane_session import lane_session, refuse_redirect  # noqa: E402
from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime  # noqa: E402
from ha_mcp_engineering.dependency.provider import (  # noqa: E402
    DirectHaDependencyProvider,
)
from ha_mcp_engineering.dependency.service import (  # noqa: E402
    EntityDependencyAnalysisService,
)
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    F3RuntimeIntegration,
)
from ha_mcp_engineering.impact.provider import DirectHaImpactProvider  # noqa: E402
from ha_mcp_engineering.impact.service import (  # noqa: E402
    ChangeImpactAnalysisService,
)
from ha_mcp_engineering.providers.ha_2026_8_device_compatibility import (  # noqa: E402
    ADAPTER_IDS_BY_HA_VERSION as HA_DEVICE_ADAPTER_IDS_BY_HA_VERSION,
    adapt_ha_get_device_composite_result,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    ErrorCode,
    GovernanceError,
)
from ha_mcp_engineering.governance.resources import (  # noqa: E402
    ConfigurationResourceGateway,
    compare_resource_verification,
    resource_identity_matches,
)
from ha_mcp_engineering.governance.normalize import (  # noqa: E402
    normalize_automation,
)
from ha_mcp_engineering.governance.helper_dependency import (  # noqa: E402
    INPUT_BOOLEAN_DEPENDENCY_MODEL,
    HelperDependencyRiskService,
)
from ha_mcp_engineering.governance.input_boolean_dependency import (  # noqa: E402
    build_input_boolean_dependency_binding,
)
from ha_mcp_engineering.governance.helper_state import (  # noqa: E402
    HELPER_STATE_PROVIDER,
    HelperStateGateway,
    HelperStateGatewayError,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    AutomationGateway,
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    end_request,
)
from ha_mcp_engineering.trace_normalization import fetch_normalized_trace_list  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import CoreRuntime  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    INTERNAL_ONLY_DELEGATED_READS,
    RETIRED_DELEGATED_READS,
    static_tool_requirements,
)
from ha_mcp_engineering.ha_core_readmission.device_registry import (  # noqa: E402
    DeviceRegistrySchema,
    assess_device_registry,
)
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    ALIAS_PREFIX,
    UpstreamReadGateway,
)
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402
from ha_mcp_engineering.tools import registered_tools  # noqa: E402
from ha_mcp_engineering.tools import search as native_search  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)


def _environment_path(name: str) -> Path | None:
    """Return one explicitly configured path without treating cwd as a value."""

    value = os.environ.get(name, "").strip()
    return Path(value) if value else None


# This harness onboards and drives one disposable Core on loopback, so the URL
# it is started with is that bare origin: http, 127.0.0.1 or [::1], an optional
# port, and no userinfo, path or query, nor a name that only resolves to
# loopback. A config flow id is what Core issues for a config entry flow: a
# ULID, 26 characters of Crockford base32 with the first one 0 to 7
# (ConfigEntriesFlowManager.async_init, ulid_util.ulid_now(); an options flow
# id is a different thing, 32 hex digits, and this harness sends none).
_LOOPBACK_CORE = re.compile(r"http://(?:127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
_FLOW_ID = re.compile("[0-7][0-9A-HJKMNP-TV-Z]{25}")
# Code-owned refusals: never the URL, a path, a token or a payload.
CORE_URL_REFUSED, CORE_PATH_REFUSED = "real_ha_url_not_loopback", "real_ha_path_not_rooted"
CORE_TARGET_REFUSED, FLOW_ID_REFUSED = "real_ha_target_not_configured_core", "real_ha_flow_id_not_listed"


def loopback_core_url(value):
    """The Core URL this harness may start against; anything else is refused."""
    url = value.rstrip("/") if type(value) is str else ""
    if _LOOPBACK_CORE.fullmatch(url) is None:
        raise ValueError(CORE_URL_REFUSED)
    return url


HA_URL = loopback_core_url(os.environ.get("REAL_HA_URL", "http://127.0.0.1:8123"))
CLIENT_ID = f"{HA_URL}/"

# The one lane whose Core is not on loopback (the Thread/Matter A2 lane) starts it
# on an internal Docker network it created itself. REAL_HA_URL above stays
# loopback-only; that Core arrives only through use_internal_lane_core, as a bare
# http://<IPv4>:8123 origin inside the subnet the runner read from its own network.
_LANE_CORE = re.compile(r"http://((?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){3}):8123")
LANE_CORE_REFUSED, LANE_SUBNET_REFUSED = "real_ha_lane_core_not_bare_ipv4", "real_ha_lane_subnet_not_usable"
LANE_CORE_OUTSIDE, LANE_CORE_ALREADY_SET = "real_ha_lane_core_outside_subnet", "real_ha_lane_core_already_set"
_lane_core = None


def use_internal_lane_core(origin, subnet):
    """Bind this process to the A2 runner's Core; anything else is refused before any send.

    ``origin`` is the bare ``http://<IPv4>:8123`` of that Core and ``subnet`` the
    IPv4 subnet of the internal network the runner created and inspected in this
    process. The address must be a host address inside that subnet. The accepted
    origin is bound once, and every later request is held to it.
    """
    global HA_URL, CLIENT_ID, _lane_core
    if _lane_core is not None:
        raise ValueError(LANE_CORE_ALREADY_SET)
    found = _LANE_CORE.fullmatch(origin) if type(origin) is str else None
    try:
        address = ipaddress.IPv4Address(found[1]) if found else None
    except ValueError:
        address = None
    if address is None:
        raise ValueError(LANE_CORE_REFUSED)
    try:
        network = ipaddress.IPv4Network(subnet) if type(subnet) is str else None
    except ValueError:
        network = None
    # The subnet as Docker reports one: canonical text, never wider than a /16, and never
    # loopback, where the other lanes' Cores are.
    if network is None or str(network) != subnet or not 16 <= network.prefixlen <= 30 or network.is_loopback:
        raise ValueError(LANE_SUBNET_REFUSED)
    if address not in network or address in (network.network_address, network.broadcast_address):
        raise ValueError(LANE_CORE_OUTSIDE)
    # The verified origin is this harness's only off-loopback send target (HAMCP-363).
    register_lane_origin(origin)
    HA_URL, CLIENT_ID, _lane_core = origin, f"{origin}/", origin
    return origin


def accepted_lane_core():
    """The origin use_internal_lane_core accepted in this process, or None; read-only."""
    return _lane_core


EXPECTED_HA_VERSION = os.environ.get("REAL_HA_EXPECTED_VERSION", "2026.7.2")
DEVICE_FIXTURE_PATH = _environment_path("REAL_HA_DEVICE_FIXTURE")
TOKEN_PATH = _environment_path("REAL_HA_TOKEN_FILE")
UPSTREAM_IMAGE = os.environ.get("REAL_HA_UPSTREAM_IMAGE", "")
UPSTREAM_VERSION = os.environ.get("REAL_HA_UPSTREAM_VERSION", "8.2.0")
UPSTREAM_CONTAINER = os.environ.get(
    "REAL_HA_UPSTREAM_CONTAINER", "beta23-real-ha-upstream"
)
HA_CONTRACT_CONTAINER = os.environ.get(
    "HA_CONTRACT_CONTAINER", "beta25-real-ha"
)
UPSTREAM_PORT = int(os.environ.get("REAL_HA_UPSTREAM_PORT", "18086"))
UPSTREAM_SECRET_PATH = "/beta23-real-ha-mcp"
# Exact child-device Core releases, their disposable-lane test authority,
# device-registry schema and paired ha-mcp child consumer all come from the one
# reviewed list in scripts/core_lane_bindings.py (HAMCP-159).
CHILD_CONTRACT_PHASE = "core_2026_9_child_device_semantics"
MIGRATION_CONTRACT_PHASE = "device_registry_migration_and_analysis"
MIGRATION_AUTOMATION_ID = "beta23_composite_device_reference"
FIXTURE_PLATFORM = "beta23_device_fixture"
RESOURCE_ORDER = (
    "input_boolean",
    "input_number",
    "script",
    "automation",
)
RESOURCE_IDS = {
    "input_boolean": "input_boolean.dev14_real_contract_boolean",
    "input_number": "input_number.dev14_real_contract_number",
    "script": "dev14_real_contract_script",
    "automation": "dev14_real_contract_automation",
}
CREATE_CONFIGS = {
    "input_boolean": {
        "name": "Dev14 Real Contract Boolean",
        "icon": "mdi:toggle-switch",
    },
    "input_number": {
        "name": "Dev14 Real Contract Number",
        "min": 0,
        "max": 100,
        "step": 1,
        "mode": "slider",
        "unit_of_measurement": "contract_units",
        "icon": "mdi:numeric",
    },
    "script": {
        "alias": "Dev14 real contract script",
        "description": "Behavior-free event-only disposable fixture",
        "mode": "single",
        "sequence": [
            {
                "event": "dev14_real_contract_script_observed",
                "event_data": {"source": "disposable_contract"},
            }
        ],
    },
    "automation": {
        "alias": "Dev14 real contract automation",
        "description": "Behavior-free event-only disposable fixture",
        "trigger": [
            {
                "platform": "event",
                "event_type": "dev14_real_contract_trigger",
            }
        ],
        "condition": [],
        "action": [
            {
                "event": "dev14_real_contract_automation_observed",
                "event_data": {"source": "disposable_contract"},
            }
        ],
        "mode": "single",
    },
}
UPDATE_CONFIGS = {
    "input_boolean": {
        **CREATE_CONFIGS["input_boolean"],
        "icon": "mdi:toggle-switch-off",
    },
    "input_number": {
        **CREATE_CONFIGS["input_number"],
        "max": 200,
        "step": 2,
    },
    "script": {
        **CREATE_CONFIGS["script"],
        "description": "Updated behavior-free event-only disposable fixture",
    },
    "automation": {
        **CREATE_CONFIGS["automation"],
        "description": "Updated behavior-free event-only disposable fixture",
    },
}
LEGACY_AUTOMATION_CONFIG = {
    **CREATE_CONFIGS["automation"],
    "description": (
        "Intermediate event-only legacy automation compatibility fixture"
    ),
}
F2_STANDARD_HELPER_CONFIG = {
    **CREATE_CONFIGS["input_boolean"],
    "icon": "mdi:shield-check",
}
F2_ELEVATED_AUTOMATION_CONFIG = {
    **LEGACY_AUTOMATION_CONFIG,
    "description": "Future physical action accepted through elevated policy",
    "action": [
        {
            "service": "light.turn_on",
            "target": {"entity_id": "light.disposable_f2_fixture"},
        }
    ],
}
F2_PROHIBITED_AUTOMATION_CONFIG = {
    **F2_ELEVATED_AUTOMATION_CONFIG,
    "description": "Safety-critical future action disclosed by F2 policy",
    "action": [
        {
            "service": "lock.unlock",
            "target": {"entity_id": "lock.disposable_f2_fixture"},
        }
    ],
}
F2_PROHIBITED_DEVICE_TARGET_AUTOMATION_CONFIG = {
    **F2_ELEVATED_AUTOMATION_CONFIG,
    "description": (
        "Safety-critical future action with an uncertain device target"
    ),
    "action": [
        {
            "service": "lock.unlock",
            "target": {"device_id": "disposable_nonexistent_lock_device"},
        }
    ],
}

F2_ADMIN_A = "home_assistant_admin_ingress:disposable-f2-admin-a"
F2_ADMIN_B = "home_assistant_admin_ingress:disposable-f2-admin-b"

_DIAGNOSTIC_ID_PREFIX_LENGTH = 12
_DIAGNOSTIC_MAX_CAUSE_DEPTH = 5
_DIAGNOSTIC_MAX_MISMATCHES = 10
_DIAGNOSTIC_MAX_TEXT_LENGTH = 128
_SAFE_HTTP_METHODS = frozenset(
    {"DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"}
)
_SAFE_PROVIDER_CATEGORIES = frozenset(
    {
        "configuration_invalid",
        "indeterminate_dispatch",
        "invalid_request",
        "invalid_response",
        "operation_failed",
        "operation_rejected",
        "permission_failure",
        "protocol_error",
        "provider_error",
        "provider_timeout",
        "provider_unavailable",
        "service_unavailable",
    }
)


def _bounded_diagnostic_token(
    value: object,
    *,
    maximum: int = _DIAGNOSTIC_MAX_TEXT_LENGTH,
    punctuation: str = "_-/.:",
) -> str | None:
    """Project one bounded machine-owned token, never arbitrary text."""

    if not isinstance(value, str) or not (0 < len(value) <= maximum):
        return None
    if any(
        not (character.isalnum() or character in punctuation)
        for character in value
    ):
        return None
    return value


def _bounded_diagnostic_reason_codes(value: object) -> list[str]:
    """Project only bounded, machine-owned reason-code tokens."""

    if not isinstance(value, list):
        return []
    projected = {
        token
        for item in value[:32]
        if (
            token := _bounded_diagnostic_token(
                item,
                maximum=96,
                punctuation="_-",
            )
        )
        is not None
    }
    return sorted(projected)[:16]


def _short_diagnostic_identifier(value: object) -> str | None:
    """Return only the bounded prefix of one opaque repository identifier."""

    token = _bounded_diagnostic_token(value, punctuation="_-")
    return (
        token[:_DIAGNOSTIC_ID_PREFIX_LENGTH]
        if token is not None
        else None
    )


def _bounded_error_code(value: object) -> str | None:
    candidate = getattr(value, "value", value)
    return _bounded_diagnostic_token(
        candidate,
        maximum=64,
        punctuation="_-",
    )


def _bounded_exception_chain(error: BaseException) -> list[dict[str, object]]:
    """Return a fixed, redacted projection of a bounded exception chain."""

    chain: list[dict[str, object]] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while (
        current is not None
        and len(chain) < _DIAGNOSTIC_MAX_CAUSE_DEPTH
        and id(current) not in seen
    ):
        seen.add(id(current))
        item: dict[str, object] = {
            "exception_type": (
                _bounded_diagnostic_token(
                    type(current).__name__, punctuation="_"
                )
                or "unknown"
            )
        }
        code = _bounded_error_code(getattr(current, "code", None))
        if code is not None:
            item["error_code"] = code
        details = getattr(current, "details", None)
        if isinstance(details, dict):
            status = details.get("status")
            if isinstance(status, int) and 100 <= status <= 599:
                item["http_status"] = status
            method = details.get("method")
            if method in _SAFE_HTTP_METHODS:
                item["http_method"] = method
            endpoint_category = _bounded_diagnostic_token(
                details.get("endpoint_category"),
                punctuation="_-/",
            )
            if endpoint_category is not None:
                item["endpoint_category"] = endpoint_category
            for category_key in (
                "provider_category",
                "failure_category",
            ):
                provider_category = details.get(category_key)
                if provider_category in _SAFE_PROVIDER_CATEGORIES:
                    item["provider_category"] = provider_category
                    break
        chain.append(item)
        if current.__cause__ is not None:
            current = current.__cause__
        elif not current.__suppress_context__:
            current = current.__context__
        else:
            current = None
    return chain


def _bounded_nonnegative_integer(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _diagnostic_classification(
    *,
    write_attempted: bool | None,
    write_completed: bool | None,
    readback_completed: bool | None,
    desired_state_proven: bool | None,
    successful_write_count: int | None,
    mismatch_categories: list[str],
    cause_chain: list[dict[str, object]],
) -> str:
    explicit_rejection = any(
        isinstance(item.get("http_status"), int)
        and int(item["http_status"]) >= 400
        or item.get("provider_category") == "operation_rejected"
        for item in cause_chain
    )
    if (
        write_attempted is True
        and explicit_rejection
        and successful_write_count == 0
        and write_completed is not True
    ):
        return "transport_rejected"
    if (
        write_attempted is True
        and write_completed is True
        and readback_completed is True
        and desired_state_proven is False
        and bool(mismatch_categories)
    ):
        return "write_completed_readback_mismatch"
    return "write_outcome_indeterminate"


def _bounded_f2_failure_evidence(
    *,
    scenario: str,
    operation_id: str | None,
    plan: object | None,
    task: dict[str, Any] | None,
    observed_mutation_baseline: int,
    observed_mutation_count: int,
    error: BaseException,
) -> dict[str, object]:
    """Project persisted F2 failure evidence without payload or identity data."""

    details = getattr(error, "details", None)
    if not isinstance(details, dict):
        details = {}
    plan_failure = getattr(plan, "failure_information", None)
    if not isinstance(plan_failure, dict):
        plan_failure = {}

    active_operation = None
    operations = getattr(plan, "operations", None)
    if isinstance(operations, list):
        active_operation = next(
            (
                item
                for item in operations
                if getattr(item, "operation_id", None) == operation_id
            ),
            None,
        )
    receipt = getattr(active_operation, "execution_receipt", None)
    if not isinstance(receipt, dict):
        receipt = {}
    operation_failure = getattr(
        active_operation, "failure_information", None
    )
    if not isinstance(operation_failure, dict):
        operation_failure = {}
    verification = getattr(active_operation, "verification", None)

    def count(name: str) -> int | None:
        value = details.get(name, plan_failure.get(name))
        return _bounded_nonnegative_integer(value)

    attempted_write_count = count("attempted_write_count")
    successful_write_count = count("successful_write_count")
    verified_write_count = count("verified_write_count")
    ambiguous_write_count = count("ambiguous_write_count")

    write_attempted = (
        receipt.get("write_attempted")
        if isinstance(receipt.get("write_attempted"), bool)
        else None
    )
    write_completed = (
        receipt.get("write_completed")
        if isinstance(receipt.get("write_completed"), bool)
        else None
    )
    readback_completed = (
        receipt.get("readback_completed")
        if isinstance(receipt.get("readback_completed"), bool)
        else None
    )
    readback_attempted: bool | None = None
    if (
        readback_completed is True
        or successful_write_count not in {None, 0}
        or receipt.get("write_result") == "ambiguous"
        or operation_failure.get("readback_failure_category") is not None
    ):
        readback_attempted = True

    mismatch_values: list[object] = []
    for source in (
        details.get("mismatch_fields"),
        getattr(verification, "mismatch_fields", None),
    ):
        if isinstance(source, list):
            mismatch_values.extend(source)
    mismatch_categories = sorted(
        {
            token
            for item in mismatch_values
            if (
                token := _bounded_diagnostic_token(
                    item, punctuation="_-:"
                )
            )
            is not None
        }
    )[:_DIAGNOSTIC_MAX_MISMATCHES]

    desired_state_proven = details.get("desired_state_proven")
    if not isinstance(desired_state_proven, bool):
        desired_state_proven = operation_failure.get(
            "desired_state_proven"
        )
    if not isinstance(desired_state_proven, bool):
        desired_state_proven = (
            False
            if write_completed is True
            and readback_completed is True
            and bool(mismatch_categories)
            else None
        )

    operation_status = _bounded_error_code(
        getattr(active_operation, "execution_status", None)
    )
    completed_operation_count = (
        sum(
            _bounded_error_code(getattr(item, "execution_status", None))
            == "applied_verified"
            for item in operations
        )
        if isinstance(operations, list)
        else None
    )
    failed_operation_id = _bounded_diagnostic_token(
        plan_failure.get("failed_operation_id")
        or details.get("operation_id")
        or operation_id,
        punctuation="_-",
    )
    cause_chain = _bounded_exception_chain(error)

    provider_attempts = task.get("provider_attempts") if task else None
    provider_attempt_count = (
        len(provider_attempts)
        if isinstance(provider_attempts, list)
        else None
    )
    provider_response_received: bool | None = None
    if isinstance(provider_attempts, list) and provider_attempts:
        candidate = provider_attempts[-1].get("response_received")
        if isinstance(candidate, bool):
            provider_response_received = candidate

    approval = getattr(plan, "approval", None)
    approval_state = _bounded_error_code(
        getattr(approval, "state", None)
    )
    mutation_delta = max(
        0, observed_mutation_count - observed_mutation_baseline
    )
    evidence: dict[str, object] = {
        "phase": "f2_policy_acceptance",
        "scenario": scenario,
        "operation_id": _bounded_diagnostic_token(
            operation_id, punctuation="_-"
        ),
        "plan_id_short": _short_diagnostic_identifier(
            getattr(plan, "plan_id", None)
        ),
        "task_id_short": _short_diagnostic_identifier(
            task.get("task_id") if task else None
        ),
        "plan_status": _bounded_error_code(
            getattr(plan, "status", None)
        ),
        "execution_outcome": _bounded_diagnostic_token(
            getattr(plan, "execution_outcome", None), punctuation="_-"
        ),
        "task_state": _bounded_diagnostic_token(
            task.get("state") if task else None, punctuation="_-"
        ),
        "task_terminal_outcome": _bounded_diagnostic_token(
            task.get("terminal_outcome") if task else None,
            punctuation="_-",
        ),
        "approval_authority_version": (
            getattr(approval, "authority_version", None)
            if isinstance(getattr(approval, "authority_version", None), int)
            else None
        ),
        "approval_bundle_state": _bounded_diagnostic_token(
            getattr(approval, "bundle_state", None), punctuation="_-"
        ),
        "approval_consumed": (
            approval_state == "consumed"
            if approval_state is not None
            else None
        ),
        "provider_attempt_count": provider_attempt_count,
        "provider_response_received": provider_response_received,
        "operation_execution_status": operation_status,
        "write_attempted": write_attempted,
        "write_completed": write_completed,
        "write_verified": (
            operation_status == "applied_verified"
            if operation_status is not None
            else None
        ),
        "readback_attempted": readback_attempted,
        "readback_completed": readback_completed,
        "desired_state_proven": desired_state_proven,
        "attempted_write_count": attempted_write_count,
        "successful_write_count": successful_write_count,
        "verified_write_count": verified_write_count,
        "ambiguous_write_count": ambiguous_write_count,
        "completed_operation_count": completed_operation_count,
        "failed_operation_id": failed_operation_id,
        "mismatch_categories": mismatch_categories,
        "observed_mutation": (
            "recorded" if mutation_delta > 0 else "not_recorded"
        ),
        "diagnostic_classification": _diagnostic_classification(
            write_attempted=write_attempted,
            write_completed=write_completed,
            readback_completed=readback_completed,
            desired_state_proven=desired_state_proven,
            successful_write_count=successful_write_count,
            mismatch_categories=mismatch_categories,
            cause_chain=cause_chain,
        ),
        "cause_chain": cause_chain,
        "cleanup_attempted": None,
        "cleanup_succeeded": None,
        "cleanup_failure_category": None,
    }
    return evidence


def _attach_cleanup_evidence(
    error: BaseException,
    *,
    attempted: bool,
    succeeded: bool | None,
    failure: BaseException | None,
) -> None:
    diagnostic = getattr(error, "contract_diagnostic", None)
    if not isinstance(diagnostic, dict):
        return
    updated = dict(diagnostic)
    updated["cleanup_attempted"] = attempted
    updated["cleanup_succeeded"] = succeeded
    updated["cleanup_failure_category"] = (
        _bounded_diagnostic_token(type(failure).__name__, punctuation="_")
        if failure is not None
        else None
    )
    setattr(error, "contract_diagnostic", updated)


def _refuse_unless_configured_core(path):
    """Refuse a path that would not be a rooted path on the configured Core.

    The path is appended to the configured URL as text, so it is rooted, and
    the host the joined URL names is still the configured one.
    """
    if type(path) is not str or not path.startswith("/"):
        raise ValueError(CORE_PATH_REFUSED)
    if _lane_core is not None and HA_URL != _lane_core:
        # A Core handed over by use_internal_lane_core stays the one this process sends to.
        raise ValueError(CORE_TARGET_REFUSED)
    try:
        target = urlsplit(f"{HA_URL}{path}").hostname
        same = bool(target) and target == urlsplit(HA_URL).hostname
    except (TypeError, ValueError):
        same = False
    if not same:
        raise ValueError(CORE_TARGET_REFUSED)


@lane_diagnostics.checked("auth", "bootstrap_http")
async def _json_request(session, method, path, *, json_body=None, data=None, token=""):
    _refuse_unless_configured_core(path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with session.request(
        method,
        harness_url(HA_URL, path),
        json=json_body,
        data=data,
        headers=headers,
        allow_redirects=False,
    ) as response:
        refuse_redirect(response.status)
        if response.status >= 400:
            raise RuntimeError(f"Disposable Home Assistant bootstrap failed at {path} ({response.status})")
        return await response.json(content_type=None)


@lane_diagnostics.checked("auth", "bootstrap")
async def bootstrap_disposable_admin() -> str:
    """Complete first-run onboarding and return an in-memory access token."""

    username = f"contract_{secrets.token_hex(6)}"
    password = secrets.token_urlsafe(32)
    timeout = aiohttp.ClientTimeout(total=30)
    _refuse_unless_configured_core("/api/onboarding")
    async with lane_session(timeout=timeout) as session:
        with lane_diagnostics.check("core_boot", "onboarding_ready"):
            for _ in range(120):
                try:
                    async with session.get(harness_url(HA_URL, "/api/onboarding"),
                                           allow_redirects=False) as response:
                        refuse_redirect(response.status)
                        if response.status == 200:
                            break
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(1)
            else:
                raise RuntimeError("Disposable Home Assistant did not become ready within 120 seconds")

        onboarding = await _json_request(session, "GET", "/api/onboarding")
        if any(item.get("done") for item in onboarding if item.get("step") == "user"):
            raise RuntimeError("Disposable Home Assistant configuration was not fresh")
        user = await _json_request(
            session,
            "POST",
            "/api/onboarding/users",
            json_body={
                "client_id": CLIENT_ID,
                "name": "Beta 25 Contract Administrator",
                "username": username,
                "password": password,
                "language": "en",
            },
        )
        auth_code = user.get("auth_code")
        if not auth_code:
            raise RuntimeError("Disposable Home Assistant did not return an onboarding authorization code")
        token = await _json_request(
            session,
            "POST",
            "/auth/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "client_id": CLIENT_ID,
            },
        )
        access_token = token.get("access_token")
        if not access_token:
            raise RuntimeError("Disposable Home Assistant did not issue an access token")
        # Complete only supported onboarding steps; failures here are contract
        # failures because the temporary instance must represent a usable Core.
        steps = {item.get("step"): bool(item.get("done")) for item in onboarding}
        if not steps.get("core_config"):
            await _json_request(
                session,
                "POST",
                "/api/onboarding/core_config",
                json_body={},
                token=access_token,
            )
        if not steps.get("integration"):
            await _json_request(
                session,
                "POST",
                "/api/onboarding/integration",
                json_body={"client_id": CLIENT_ID, "redirect_uri": CLIENT_ID},
                token=access_token,
            )
        if not steps.get("analytics"):
            await _json_request(
                session,
                "POST",
                "/api/onboarding/analytics",
                json_body={},
                token=access_token,
            )
        return access_token


def settings(token: str) -> Settings:
    return Settings(
        ha_url=HA_URL,
        ha_token=token,
        access_secret="disposable-contract-access-secret",
        port=8100,
        audit_path="/tmp/disposable-contract-audit.jsonl",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        ha_timeout_seconds=30,
        upstream_dashboard_mcp_url=(
            upstream_gateway_url(UPSTREAM_VERSION) if UPSTREAM_IMAGE else ""
        ),
    )


def upstream_gateway_url(version: str) -> str:
    """Return the upstream URL form Engineering admits for this release.

    Engineering refuses the short form for its strict-full releases before
    tools/list (``require_selector_agreement``), so those get the full-catalog
    selector. Both values come from Engineering, never a local copy.
    """

    base = f"http://127.0.0.1:{UPSTREAM_PORT}{UPSTREAM_SECRET_PATH}"
    if version in STRICT_FULL_SELECTOR_RELEASES:
        return base + EXPECTED_SELECTOR_SUFFIX
    return base


@lane_diagnostics.checked("core_boot", "runtime_ready")
async def wait_for_runtime_ready(rest: HomeAssistantRestClient) -> dict:
    """Wait for Core and the required integrations to finish starting."""

    required_components = {
        "automation",
        "config",
        "input_boolean",
        "input_number",
        "script",
        "system_log",
        "websocket_api",
    }
    for _ in range(120):
        try:
            runtime_config = await rest.request("GET", rest_path("/config"))
            components = set(runtime_config.get("components", []))
            if (
                runtime_config.get("state") == "RUNNING"
                and required_components.issubset(components)
            ):
                return runtime_config
        except Exception:
            # Startup may briefly reject authenticated API requests. The
            # bounded deadline below turns persistent failure into a contract
            # failure without exposing a response body or credential.
            pass
        await asyncio.sleep(1)
    raise RuntimeError("Disposable Home Assistant did not finish required integration setup")


async def _advance_config_flow(
    session: aiohttp.ClientSession,
    token: str,
    handler: str,
    inputs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Complete one supported config flow using only authenticated Core APIs."""

    result = await _json_request(
        session,
        "POST",
        "/api/config/config_entries/flow",
        json_body={"handler": handler, "show_advanced_options": False},
        token=token,
    )
    for user_input in inputs:
        if result.get("type") not in {"form", "menu"}:
            raise RuntimeError("Disposable Home Assistant config flow ended early")
        flow_id = result.get("flow_id")
        if not isinstance(flow_id, str) or not flow_id:
            raise RuntimeError("Disposable Home Assistant config flow omitted its id")
        if type(flow_id) is not str or _FLOW_ID.fullmatch(flow_id) is None:
            raise ValueError(FLOW_ID_REFUSED)
        result = await _json_request(
            session,
            "POST",
            f"/api/config/config_entries/flow/{flow_id}",
            json_body=user_input,
            token=token,
        )
    if result.get("type") != "create_entry":
        raise RuntimeError("Disposable Home Assistant config entry was not created")
    return result


async def _wait_for_writer_fixture(
    websocket: HomeAssistantWebSocketClient,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Wait until both writer-owned entities share one pre-2026.8 device."""

    for _ in range(60):
        entities = await websocket.command(
            {"type": "config/entity_registry/list"}
        )
        fixture_entities = [
            item
            for item in entities
            if isinstance(item, dict)
            and item.get("platform") == FIXTURE_PLATFORM
            and isinstance(item.get("entity_id"), str)
            and item["entity_id"].startswith("switch.")
        ]
        device_ids = {
            item.get("device_id") for item in fixture_entities if item.get("device_id")
        }
        if len(fixture_entities) == 2 and len(device_ids) == 1:
            devices = await websocket.command(
                {"type": "config/device_registry/list"}
            )
            return fixture_entities, devices
        await asyncio.sleep(1)
    raise RuntimeError("The exact 2026.7.2 writer did not create one composite device")


async def prepare_migration_fixture() -> None:
    """Use exact HA 2026.7.2 to persist the historical upgrade fixture."""

    if DEVICE_FIXTURE_PATH is None or TOKEN_PATH is None:
        raise RuntimeError("Fixture and token paths are required in preparation mode")
    token = await bootstrap_disposable_admin()
    configured = settings(token)
    rest = HomeAssistantRestClient(configured)
    websocket = HomeAssistantWebSocketClient(configured)
    await wait_for_runtime_ready(rest)

    timeout = aiohttp.ClientTimeout(total=30)
    async with lane_session(timeout=timeout) as session:
        for slot in ("a", "b"):
            await _advance_config_flow(
                session,
                token,
                FIXTURE_PLATFORM,
                [{"slot": slot}],
            )
        await _advance_config_flow(
            session,
            token,
            "ha_mcp_tools",
            [{"next_step_id": "tools"}, {}],
        )

    fixture_entities, devices = await _wait_for_writer_fixture(websocket)
    old_device_id = str(fixture_entities[0]["device_id"])
    composite = next(
        (
            item
            for item in devices
            if isinstance(item, dict) and item.get("id") == old_device_id
        ),
        None,
    )
    if not isinstance(composite, dict):
        raise RuntimeError("The historical composite device was not enumerable")
    config_entry_ids = {
        str(item.get("config_entry_id"))
        for item in fixture_entities
        if item.get("config_entry_id")
    }
    if len(config_entry_ids) != 2 or set(composite.get("config_entries", ())) != config_entry_ids:
        raise RuntimeError("The writer did not bind both config entries to one device")

    entity_ids = sorted(str(item["entity_id"]) for item in fixture_entities)
    automation = {
        "id": MIGRATION_AUTOMATION_ID,
        "alias": "Beta 23 composite device reference",
        "description": "Untriggered disposable direct-device reference fixture",
        "trigger": [
            {
                "platform": "event",
                "event_type": "beta23_composite_contract_never_fired",
            }
        ],
        "condition": [],
        "action": [
            {
                "service": "switch.turn_on",
                "target": {"device_id": old_device_id},
            },
            {
                "event": "beta23_composite_contract_observed",
                "event_data": {"entity_id": entity_ids[0]},
            },
        ],
        "mode": "single",
    }
    await rest.request(
        "POST",
        rest_path("/config/automation/config/{}", MIGRATION_AUTOMATION_ID),
        automation,
    )
    await harness_request(rest.settings, "POST", "/services/automation/reload", {})

    DEVICE_FIXTURE_PATH.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "writer_version": "2026.7.2",
                "old_composite_device_id": old_device_id,
                "config_entry_ids": sorted(config_entry_ids),
                "primary_config_entry_id": composite.get(
                    "primary_config_entry"
                ),
                "entity_ids": entity_ids,
                "automation_id": MIGRATION_AUTOMATION_ID,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    TOKEN_PATH.write_text(token, encoding="utf-8")
    TOKEN_PATH.chmod(0o600)
    # Registry stores use delayed writes. Keep the exact writer alive long
    # enough to persist through its own storage layer before graceful shutdown.
    await asyncio.sleep(12)


def _load_prepared_token() -> str:
    """Load the ephemeral token retained only for this disposable upgrade."""

    if TOKEN_PATH is None or not TOKEN_PATH.is_file():
        raise RuntimeError("The disposable writer token is unavailable")
    token = TOKEN_PATH.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("The disposable writer token is empty")
    return token


def _load_device_fixture() -> dict[str, Any]:
    """Read the bounded, non-secret migration marker produced by 2026.7.2."""

    if DEVICE_FIXTURE_PATH is None or not DEVICE_FIXTURE_PATH.is_file():
        raise RuntimeError("The disposable device migration marker is unavailable")
    value = json.loads(DEVICE_FIXTURE_PATH.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or value.get("writer_version") != "2026.7.2"
        or value.get("automation_id") != MIGRATION_AUTOMATION_ID
    ):
        raise RuntimeError("The disposable device migration marker is invalid")
    return value


class _ObservedConfigurationGateway:
    """Record bounded mutation results while delegating to the real gateway."""

    def __init__(self, gateway: ConfigurationResourceGateway):
        self.gateway = gateway
        self.mutations: list[dict[str, object]] = []

    async def read(
        self, resource_type: str, resource_id: str
    ) -> dict | None:
        return await self.gateway.read(resource_type, resource_id)

    async def write(
        self,
        action: str,
        resource_type: str,
        resource_id: str,
        approved_config: dict,
    ):
        result = await self.gateway.write(
            action,
            resource_type,
            resource_id,
            approved_config,
        )
        self.mutations.append(
            {
                "action": action,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "result": copy.deepcopy(result),
            }
        )
        return result

    async def validate_all(self):
        return await self.gateway.validate_all()


class _LegacyAutomationCompatibilityGateway:
    """Expose the contract-v1 automation interface over the reviewed gateway."""

    def __init__(self, gateway: ConfigurationResourceGateway):
        self.gateway = gateway

    async def get(self, automation_id: str) -> dict | None:
        return await self.gateway.read("automation", automation_id)

    async def write(self, automation_id: str, config: dict):
        return await self.gateway.write(
            "update", "automation", automation_id, config
        )

    async def validate(self):
        return await self.gateway.validate_all()


class _ObservedHelperStateGateway:
    """Observe only bounded lifecycle facts around the real exact gateway."""

    def __init__(self, gateway: HelperStateGateway):
        self.gateway = gateway
        self.dispatches: list[dict[str, str]] = []
        self.lifecycle_trace: list[str] = []
        self.lose_next_response = False

    async def read_state(self, entity_id: str) -> dict[str, Any]:
        return await self.gateway.read_state(entity_id)

    async def planning_evidence(self, entity_id: str) -> dict[str, Any]:
        return await self.gateway.planning_evidence(entity_id)

    async def set_state(
        self,
        entity_id: str,
        desired_state: str,
        *,
        before_dispatch,
    ):
        async def record_durable_intent() -> None:
            await before_dispatch()
            self.lifecycle_trace.append("durable_intent_committed")

        result = await self.gateway.set_state(
            entity_id,
            desired_state,
            before_dispatch=record_durable_intent,
        )
        self.dispatches.append(
            {"entity_id": entity_id, "desired_state": desired_state}
        )
        self.lifecycle_trace.append("provider_dispatched")
        if self.lose_next_response:
            self.lose_next_response = False
            raise HelperStateGatewayError(
                "dispatch_indeterminate", dispatched=True
            )
        return result


def _assert_exact_resource(
    resource_type: str,
    resource_id: str,
    desired: dict,
    actual: dict | None,
) -> str:
    """Require exact identity and normalized desired/readback equality."""

    assert resource_identity_matches(resource_type, resource_id, actual)
    comparison = compare_resource_verification(
        resource_type, desired, actual
    )
    assert comparison.semantic_match
    return comparison.binding_approved_fingerprint


def _assert_strict_configuration_check(result) -> None:
    """Require the exact successful response shape pinned by contract v2."""

    assert isinstance(result, dict)
    assert set(result) == {"result", "errors", "warnings"}
    assert result["result"] == "valid"
    assert result["errors"] is None
    assert result["warnings"] is None


def _configuration_operations() -> list[dict]:
    """Build one linearly ordered, behavior-free four-resource create plan."""

    operations = []
    prior_operation_id = None
    for resource_type in RESOURCE_ORDER:
        operation_id = f"create_{resource_type}"
        operation = {
            "operation_id": operation_id,
            "resource_type": (
                "helper"
                if resource_type in {"input_boolean", "input_number"}
                else resource_type
            ),
            "action": "create",
            "target_id": RESOURCE_IDS[resource_type],
            "depends_on": (
                [prior_operation_id] if prior_operation_id else []
            ),
            "proposed_config": copy.deepcopy(
                CREATE_CONFIGS[resource_type]
            ),
        }
        if resource_type in {"input_boolean", "input_number"}:
            operation["helper_type"] = resource_type
        operations.append(operation)
        prior_operation_id = operation_id
    return operations


async def _run_governed_configuration_contract(
    gateway: ConfigurationResourceGateway,
    token: str,
) -> None:
    """Exercise planning, external approval, apply, and idempotent reapply."""

    observed = _ObservedConfigurationGateway(gateway)
    with tempfile.TemporaryDirectory(
        prefix="dev14-real-ha-contract-"
    ) as directory:
        contract_root = Path(directory)
        audit_secret = "disposable-dev14-contract-audit-secret"
        service = ChangeGovernanceService(
            ChangePlanRepository(contract_root / "plans"),
            observed,
            AuditLogger(
                str(contract_root / "audit.jsonl"),
                audit_secret,
            ),
            sensitive_values=(audit_secret, token),
        )
        telemetry, context = begin_request(
            "dev14-real-ha-configuration-contract"
        )
        telemetry.caller_id = "dev14-real-ha-contract-caller"
        try:
            created = await service.create_configuration_plan(
                title="Dev14 disposable real Home Assistant contract",
                description=(
                    "Create four behavior-free fixtures in the disposable "
                    "pinned Home Assistant instance."
                ),
                operations=_configuration_operations(),
                caller_context={
                    "environment": "disposable_pinned_home_assistant"
                },
            )
            assert created["contract_version"] == 2
            assert created["operation"] == "configuration_plan"
            assert created["status"] == "awaiting_approval"
            assert created["execution_outcome"] == "not_started"
            assert len(created["operations"]) == len(RESOURCE_ORDER)

            pending = service.approve(
                created["plan_id"], created["plan_hash"]
            )
            assert pending["status"] == "approval_pending"
            assert (
                pending["approval_lifecycle"]
                == "approval_pending_external"
            )
            assert pending["approval_state"] == "external_pending"
            assert pending["bound_plan_hash"] == created["plan_hash"]
            assert pending["external_approval_required"] is True

            review, csrf = await service.issue_external_csrf(
                created["plan_id"], pending["challenge_id"]
            )
            assert review["plan_hash"] == created["plan_hash"]
            assert review["approval_state"] == "external_pending"
            assert review["operation_count"] == len(RESOURCE_ORDER)
            assert all(
                item["semantic_projection"]["projection_complete"] is True
                for item in review["operation_summaries"]
            )

            approved = await service.decide_external_approval(
                plan_id=created["plan_id"],
                challenge_id=pending["challenge_id"],
                expected_plan_hash=created["plan_hash"],
                approval_kind="apply",
                csrf_nonce=csrf,
                decision="approve",
                approver_principal=(
                    "home_assistant_admin_ingress:"
                    "disposable-contract-reviewer"
                ),
            )
            assert approved["status"] == "approved"
            assert approved["approval_kind"] == "apply"

            applied = await service.apply(
                created["plan_id"], created["plan_hash"]
            )
            assert applied["status"] == "applied"
            assert applied["execution_outcome"] == "applied"
            assert applied["configuration_check_status"] == "valid"
            assert applied["hash_validation"] == {
                "performed": True,
                "result": "matched",
            }
            assert len(observed.mutations) == len(RESOURCE_ORDER)
            assert [
                mutation["resource_type"]
                for mutation in observed.mutations
            ] == list(RESOURCE_ORDER)
            assert [
                mutation["action"] for mutation in observed.mutations
            ] == ["create"] * len(RESOURCE_ORDER)
            assert [
                receipt["target_id"]
                for receipt in applied["operations"]
            ] == [
                RESOURCE_IDS[resource_type]
                for resource_type in RESOURCE_ORDER
            ]

            expected_fingerprints = {
                resource_type: _assert_exact_resource(
                    resource_type,
                    RESOURCE_IDS[resource_type],
                    CREATE_CONFIGS[resource_type],
                    await gateway.read(
                        resource_type, RESOURCE_IDS[resource_type]
                    ),
                )
                for resource_type in RESOURCE_ORDER
            }
            for receipt in applied["operations"]:
                resolved_type = (
                    receipt["helper_type"]
                    if receipt["resource_type"] == "helper"
                    else receipt["resource_type"]
                )
                expected_fingerprint = expected_fingerprints[resolved_type]
                assert receipt["execution_status"] == "applied_verified"
                assert (
                    receipt["verification"]["desired_fingerprint"]
                    == expected_fingerprint
                )
                assert (
                    receipt["verification"]["actual_fingerprint"]
                    == expected_fingerprint
                )
                assert (
                    receipt["execution_receipt"][
                        "resulting_fingerprint"
                    ]
                    == expected_fingerprint
                )

            for mutation in observed.mutations:
                resource_type = str(mutation["resource_type"])
                result = mutation["result"]
                if resource_type in {"automation", "script"}:
                    assert result == {"result": "ok"}
                    continue
                _assert_exact_resource(
                    resource_type,
                    str(mutation["resource_id"]),
                    CREATE_CONFIGS[resource_type],
                    result if isinstance(result, dict) else None,
                )

            mutation_count = len(observed.mutations)
            reapplied = await service.apply(
                created["plan_id"], created["plan_hash"]
            )
            assert reapplied["status"] == "already_applied"
            assert reapplied["execution_outcome"] == "applied"
            assert reapplied["hash_validation"] == {
                "performed": True,
                "result": "matched",
            }
            assert len(observed.mutations) == mutation_count
            assert all(
                item["execution_status"] == "applied_verified"
                for item in reapplied["operations"]
            )
        finally:
            end_request(context)


async def _approve_helper_state_plan(
    service: ChangeGovernanceService,
    created: dict[str, Any],
    *,
    principal: str,
) -> dict[str, Any]:
    plan = created["plan"]
    pending = service.approve(plan["plan_id"], plan["plan_hash"])
    approved = await _decide_f2_action(
        service,
        plan,
        pending,
        principal=principal,
    )
    assert approved["status"] == "approved"
    assert approved["approval_kind"] == "apply"
    return plan


def _assert_helper_state_task(
    service: ChangeGovernanceService,
    runtime: F3RuntimeIntegration,
    applied: dict[str, Any],
    *,
    provider_response_received: bool,
) -> None:
    assert applied["task_state"] == "succeeded_verified"
    task = service.get_execution_task(applied["task_id"])
    assert task["state"] == "succeeded_verified"
    assert task["provider_attempt_count"] == 1
    assert task["provider_attempts"][0]["response_received"] is (
        provider_response_received
    )
    declarations = runtime.children.declarations_for_task(
        applied["task_id"]
    )
    assert len(declarations) == 1
    child = runtime.children.get(declarations[0]["child_id"])
    assert child is not None
    assert child.normalized_outcome == "succeeded_verified"
    assert child.dispatch_count == 1
    assert child.dispatch_intent is not None


async def _run_governed_helper_state_contract(
    gateway: ConfigurationResourceGateway,
    rest: HomeAssistantRestClient,
    websocket: HomeAssistantWebSocketClient,
    token: str,
) -> dict[str, object]:
    """Exercise the exact helper state lifecycle against disposable Core."""

    # Use the production composition, including build and final-dispatch Core
    # authority. A standalone DependencyIndex cannot establish signed semantic
    # applicability, even when a separate capability-count test passed earlier.
    core_runtime = CoreRuntime()
    dependency_runtime = DependencyAnalysisRuntime()
    with tempfile.TemporaryDirectory(prefix="helper-core-authority-") as directory:
        try:
            configured = settings(token)
            if _core_test_authority(EXPECTED_HA_VERSION):
                from core_registry_contract_lane import configure_with_test_authority
                await configure_with_test_authority(
                    core_runtime, configured, cache_path=Path(directory) / "core.json",
                    expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""),
                    core_version=EXPECTED_HA_VERSION)
            else:
                core_runtime.configure(configured)
                await core_runtime.reconcile_once("startup")
            dependency_runtime.configure(
                rest, websocket, secret="disposable-beta37-dependency-evidence",
                core_runtime=core_runtime)
            assert isinstance(dependency_runtime.require().index.provider, DirectHaDependencyProvider)
            result = await _run_governed_helper_state_with_authority(
                gateway, rest, websocket, token, core_runtime,
                dependency_runtime.require().index)
            assert all(core_runtime.health_snapshot()[name] == 0 for name in (
                "issued_lease_count", "active_commit_count", "fallback_count"))
            return result
        finally:
            await dependency_runtime.shutdown()
            monitor = core_runtime._connection_monitor_task
            core_runtime.request_reconciliation(connection_changed=True)
            if monitor is not None:
                await asyncio.gather(monitor, return_exceptions=True)


async def _run_governed_helper_state_with_authority(
    gateway, rest, websocket, token, core_runtime, dependency_index,
) -> dict[str, object]:

    exact_gateway = _ObservedHelperStateGateway(
        HelperStateGateway(rest, websocket)
    )
    # HAMCP-285: the production input_boolean reader is the target-scoped
    # v14 builder; a v13 binding is replan-only and never approvable.
    dependency_risk = HelperDependencyRiskService(
        dependency_index, binding_builder=build_input_boolean_dependency_binding
    )

    async def forbidden_upstream_identity() -> dict[str, str]:
        raise AssertionError(
            "exact helper state unexpectedly requested delegated identity"
        )

    with tempfile.TemporaryDirectory(
        prefix="beta37-real-ha-helper-state-"
    ) as directory:
        contract_root = Path(directory)
        audit_secret = "disposable-beta37-helper-state-audit-secret"
        legacy_gateway = _LegacyAutomationCompatibilityGateway(gateway)
        service = ChangeGovernanceService(
            ChangePlanRepository(contract_root / "plans"),
            legacy_gateway,
            AuditLogger(
                str(contract_root / "audit.jsonl"), audit_secret
            ),
            sensitive_values=(audit_secret, token),
            helper_state_gateway=exact_gateway,
            helper_dependency_risk_reader=dependency_risk.assess,
        )
        runtime = F3RuntimeIntegration(
            service=service,
            storage_root=str(contract_root / "plans"),
            configuration_gateway=gateway,
            backup_gateway=None,
            lifecycle_gateway=None,
            helper_state_gateway=exact_gateway,
            provider_identity_reader=forbidden_upstream_identity,
            retention_days=90,
            core_runtime=core_runtime,
        )
        service.f3_runtime = runtime
        await runtime.recover_once("startup")

        telemetry, context = begin_request(
            "beta37-real-ha-helper-state-contract"
        )
        telemetry.caller_id = "beta37-real-ha-helper-state-caller"
        try:
            entity_id = RESOURCE_IDS["input_boolean"]
            initial = await exact_gateway.read_state(entity_id)
            assert initial["state"] == "off"

            dispatch_baseline = len(exact_gateway.dispatches)
            trace_baseline = len(exact_gateway.lifecycle_trace)
            turn_on = await service.create_helper_state_plan(
                entity_id=entity_id,
                desired_state="on",
                expiration_minutes=5,
            )
            helper_policy = turn_on["plan"]["policy_decision"]
            helper_validation = turn_on["plan"]["validation_results"]
            helper_risk = turn_on["plan"]["risk"]
            helper_operational = turn_on["plan"].get("operational")
            helper_baseline = (
                helper_operational.get("baseline")
                if isinstance(helper_operational, dict)
                else None
            )
            helper_dependency = (
                helper_baseline.get("dependency_risk")
                if isinstance(helper_baseline, dict)
                else None
            )
            helper_dependency = (
                helper_dependency
                if isinstance(helper_dependency, dict)
                else {}
            )
            helper_diagnostic = {
                "provider": _bounded_diagnostic_token(
                    turn_on.get("provider"), punctuation="_-"
                ),
                "fallback": _bounded_diagnostic_token(
                    turn_on.get("fallback"), punctuation="_-"
                ),
                "risk_level": _bounded_diagnostic_token(
                    helper_risk.get("level"), punctuation="_-"
                ),
                "policy_class": _bounded_diagnostic_token(
                    helper_policy.get("policy_class"), punctuation="_-"
                ),
                "risk_delta": _bounded_diagnostic_token(
                    helper_policy.get("risk_delta"), punctuation="_-"
                ),
                "physical_consequence": _bounded_diagnostic_token(
                    helper_policy.get("physical_consequence"), punctuation="_-"
                ),
                "dependency_evidence_complete": helper_validation.get(
                    "dependency_evidence_complete"
                ),
                "dependency_semantic_precision": _bounded_diagnostic_token(
                    helper_validation.get("dependency_semantic_precision"),
                    punctuation="_-",
                ),
                "coverage_failure_reason_codes": (
                    _bounded_diagnostic_reason_codes(
                        helper_dependency.get("coverage_failure_reason_codes")
                    )
                ),
                "execution_block_reason_codes": (
                    _bounded_diagnostic_reason_codes(
                        helper_validation.get("execution_block_reason_codes")
                    )
                ),
                "consequence_uncertainty_reason_codes": (
                    _bounded_diagnostic_reason_codes(
                        helper_validation.get(
                            "consequence_uncertainty_reason_codes"
                        )
                    )
                ),
                "execution_contract_complete": helper_validation.get(
                    "execution_contract_complete"
                ),
                "execution_eligible": helper_validation.get(
                    "dependency_execution_eligible"
                ),
                "owner_decision_required": helper_validation.get(
                    "owner_decision_required"
                ),
                "dispatch_count": len(exact_gateway.dispatches),
            }
            helper_checks = {
                "provider": turn_on["provider"] == HELPER_STATE_PROVIDER,
                "fallback": turn_on["fallback"] == "none",
                "risk_level": helper_risk["level"] == "low",
                "policy_class": helper_policy["policy_class"]
                == "standard_admin",
                "risk_delta": helper_policy["risk_delta"] == "low",
                "physical_consequence": helper_policy["physical_consequence"]
                == "none",
                "dependency_evidence_complete": helper_validation[
                    "dependency_evidence_complete"
                ]
                is True,
                "dependency_model": helper_dependency.get("model")
                == INPUT_BOOLEAN_DEPENDENCY_MODEL,
                "planning_dispatch_count": len(exact_gateway.dispatches)
                == dispatch_baseline,
            }
            for missing_key, passed in helper_checks.items():
                _assert_device_contract(
                    passed,
                    "helper_state_control",
                    missing_key=missing_key,
                    diagnostic=helper_diagnostic,
                )
            assert helper_dependency.get("home_assistant_version_observed") == EXPECTED_HA_VERSION
            assert dependency_index.snapshot.semantic_evidence.matches(EXPECTED_HA_VERSION)
            if _core_test_authority(EXPECTED_HA_VERSION):
                assert helper_dependency.get("reviewed_core_semantics", {}).get("core_version") == EXPECTED_HA_VERSION
            _assert_device_contract(
                (await exact_gateway.read_state(entity_id))["state"] == "off",
                "helper_state_control",
                missing_key="planning_state_unchanged",
                diagnostic=helper_diagnostic,
            )

            on_plan = await _approve_helper_state_plan(
                service,
                turn_on,
                principal=(
                    "home_assistant_admin_ingress:"
                    "disposable-beta37-on-reviewer"
                ),
            )
            on_result = await service.apply(
                on_plan["plan_id"], on_plan["plan_hash"]
            )
            _assert_helper_state_task(
                service,
                runtime,
                on_result,
                provider_response_received=True,
            )
            assert len(exact_gateway.dispatches) == dispatch_baseline + 1
            assert exact_gateway.dispatches[-1] == {
                "entity_id": entity_id,
                "desired_state": "on",
            }
            assert exact_gateway.lifecycle_trace[trace_baseline:] == [
                "durable_intent_committed",
                "provider_dispatched",
            ]
            assert (await exact_gateway.read_state(entity_id))["state"] == (
                "on"
            )

            duplicate = await service.apply(
                on_plan["plan_id"], on_plan["plan_hash"]
            )
            assert duplicate["status"] == "already_applied"
            assert duplicate["redispatch_performed"] is False
            assert len(exact_gateway.dispatches) == dispatch_baseline + 1

            turn_off = await service.create_helper_state_plan(
                entity_id=entity_id,
                desired_state="off",
                expiration_minutes=5,
            )
            off_plan = await _approve_helper_state_plan(
                service,
                turn_off,
                principal=(
                    "home_assistant_admin_ingress:"
                    "disposable-beta37-off-reviewer"
                ),
            )
            assert off_plan["plan_id"] != on_plan["plan_id"]
            off_result = await service.apply(
                off_plan["plan_id"], off_plan["plan_hash"]
            )
            _assert_helper_state_task(
                service,
                runtime,
                off_result,
                provider_response_received=True,
            )
            assert len(exact_gateway.dispatches) == dispatch_baseline + 2
            assert exact_gateway.dispatches[-1]["desired_state"] == "off"
            assert (await exact_gateway.read_state(entity_id))["state"] == (
                "off"
            )

            uncertain = await service.create_helper_state_plan(
                entity_id=entity_id,
                desired_state="on",
                expiration_minutes=5,
            )
            uncertain_plan = await _approve_helper_state_plan(
                service,
                uncertain,
                principal=(
                    "home_assistant_admin_ingress:"
                    "disposable-beta37-uncertain-reviewer"
                ),
            )
            exact_gateway.lose_next_response = True
            uncertain_result = await service.apply(
                uncertain_plan["plan_id"], uncertain_plan["plan_hash"]
            )
            _assert_helper_state_task(
                service,
                runtime,
                uncertain_result,
                provider_response_received=False,
            )
            assert len(exact_gateway.dispatches) == dispatch_baseline + 3
            assert (await exact_gateway.read_state(entity_id))["state"] == (
                "on"
            )
            assert runtime.health()["fallback_count"] == 0
            return {
                "off_to_on": "succeeded_verified",
                "duplicate_dispatch_count": 0,
                "on_to_off": "succeeded_verified",
                "uncertain_response": "readback_verified",
                "provider_dispatch_count": 3,
                "fallback_count": 0,
            }
        finally:
            end_request(context)


async def _run_legacy_automation_compatibility_contract(
    gateway: AutomationGateway,
) -> None:
    """Preserve the preexisting automation-only real-HA contract."""

    automation_id = RESOURCE_IDS["automation"]
    before = await gateway.get(automation_id)
    assert before and before.get("id") == automation_id
    assert normalize_automation(before) == normalize_automation(
        CREATE_CONFIGS["automation"]
    )

    result = await gateway.write(
        automation_id,
        copy.deepcopy(LEGACY_AUTOMATION_CONFIG),
    )
    assert result == {"result": "ok"}
    readback = await gateway.get(automation_id)
    assert readback and readback.get("id") == automation_id
    assert normalize_automation(readback) == normalize_automation(
        LEGACY_AUTOMATION_CONFIG
    )
    _assert_strict_configuration_check(await gateway.validate())


async def _decide_f2_action(
    service: ChangeGovernanceService,
    created: dict,
    pending: dict,
    *,
    principal: str,
) -> dict:
    """Complete exactly the active bounded administrator action."""

    review, csrf = await service.issue_external_csrf(
        created["plan_id"], pending["challenge_id"]
    )
    assert review["plan_hash"] == created["plan_hash"]
    assert review["approval_action"] == pending["approval_action"]
    # HAMCP-213 D1: the safety-critical acknowledgement names every reviewed
    # object and the bound comparison hash, as the Ingress form submits them.
    safety = (
        review.get("safety_critical_acknowledgement") or {}
        if pending["approval_action"] == "safety_critical_acknowledgement"
        else {}
    )
    return await service.decide_external_approval(
        plan_id=created["plan_id"],
        challenge_id=pending["challenge_id"],
        expected_plan_hash=created["plan_hash"],
        approval_kind="apply",
        approval_action=pending["approval_action"],
        csrf_nonce=csrf,
        decision="approve",
        approver_principal=principal,
        acknowledged_objects=tuple(
            row["object_ref"] for row in safety.get("objects", [])
        ),
        acknowledged_projection_hash=safety.get("projection_hash", ""),
    )


def _assert_single_task_dispatch(
    service: ChangeGovernanceService,
    plan_id: str,
    task_id: str,
) -> dict:
    tasks = service.list_execution_tasks(plan_id=plan_id)
    assert tasks["count"] == 1
    task = service.get_execution_task(task_id)
    assert task["task_id"] == task_id
    assert task["state"] == "succeeded_verified"
    assert task["provider_attempt_count"] == 1
    assert task["provider_attempts"][0]["response_received"] is True
    assert isinstance(
        task["provider_attempts"][0].get("response_recorded_at"), str
    )
    assert task["verification_summary"][
        "provider_response_received"
    ] is True
    assert sum(
        event["event_type"] == "dispatch_attempted"
        for event in task["lifecycle_events"]
    ) == 1
    return task


async def _run_f2_policy_acceptance_contract(
    gateway: ConfigurationResourceGateway,
    token: str,
) -> dict[str, object]:
    """Exercise standard, elevated, and prohibited F2 policy in disposable HA."""

    observed = _ObservedConfigurationGateway(gateway)
    scenario = "setup"
    active_plan_id: str | None = None
    active_operation_id: str | None = None
    observed_mutation_baseline = 0
    with tempfile.TemporaryDirectory(
        prefix="f2-real-ha-contract-"
    ) as directory:
        service = ChangeGovernanceService(
            ChangePlanRepository(Path(directory) / "plans"),
            observed,
            sensitive_values=(token,),
        )
        telemetry, context = begin_request(
            "f2-real-ha-policy-contract"
        )
        telemetry.caller_id = "f2-real-ha-contract-caller"
        try:
            scenario = "standard_admin"
            active_operation_id = "standard_helper_update"
            observed_mutation_baseline = len(observed.mutations)
            standard = await service.create_configuration_plan(
                title="F2 disposable standard plan",
                description="Update one harmless helper configuration.",
                operations=[
                    {
                        "operation_id": "standard_helper_update",
                        "resource_type": "helper",
                        "helper_type": "input_boolean",
                        "action": "update",
                        "target_id": RESOURCE_IDS["input_boolean"],
                        "depends_on": [],
                        "proposed_config": copy.deepcopy(
                            F2_STANDARD_HELPER_CONFIG
                        ),
                    }
                ],
            )
            active_plan_id = standard["plan_id"]
            assert standard["policy_decision"]["policy_class"] == (
                "standard_admin"
            )
            assert standard["policy_decision"][
                "required_acknowledgements"
            ] == ["plan_approval"]
            assert len(observed.mutations) == 0
            standard_pending = service.approve(
                standard["plan_id"], standard["plan_hash"]
            )
            standard_approved = await _decide_f2_action(
                service,
                standard,
                standard_pending,
                principal=F2_ADMIN_A,
            )
            assert standard_approved["status"] == "approved"
            assert len(observed.mutations) == 0
            standard_applied = await service.apply(
                standard["plan_id"], standard["plan_hash"]
            )
            assert standard_applied["status"] == "applied"
            assert len(observed.mutations) == 1
            _assert_exact_resource(
                "input_boolean",
                RESOURCE_IDS["input_boolean"],
                F2_STANDARD_HELPER_CONFIG,
                await gateway.read(
                    "input_boolean", RESOURCE_IDS["input_boolean"]
                ),
            )
            _assert_single_task_dispatch(
                service,
                standard["plan_id"],
                standard_applied["task_id"],
            )
            standard_duplicate = await service.apply(
                standard["plan_id"], standard["plan_hash"]
            )
            assert standard_duplicate["status"] == "already_applied"
            assert standard_duplicate["task_id"] == standard_applied["task_id"]
            assert standard_duplicate["task_reused"] is True
            assert len(observed.mutations) == 1
            standard_task = _assert_single_task_dispatch(
                service,
                standard["plan_id"],
                standard_applied["task_id"],
            )
            assert sum(
                event["event_type"] == "duplicate_apply_prevented"
                for event in standard_task["lifecycle_events"]
            ) == 1
            standard_events = [
                event["event_type"]
                for event in standard_task["lifecycle_events"]
            ]
            assert standard_events.index("task_created") < (
                standard_events.index("approval_consumed")
            ) < standard_events.index("dispatch_attempted")
            assert standard_task["approval_reference"][
                "approval_bundle_state"
            ] == "consumed"

            scenario = "elevated_admin"
            active_operation_id = "elevated_automation_update"
            observed_mutation_baseline = len(observed.mutations)
            traces_before = await fetch_normalized_trace_list(
                gateway.websocket_client.command,
                RESOURCE_IDS["automation"],
                known_secrets=(token,),
            )
            trace_ids_before = tuple(
                trace.run_id for trace in traces_before.headers
            )
            elevated = await service.create_configuration_plan(
                title="F2 disposable elevated plan",
                description=(
                    "Configure, but do not trigger, one future physical action."
                ),
                operations=[
                    {
                        "operation_id": "elevated_automation_update",
                        "resource_type": "automation",
                        "action": "update",
                        "target_id": RESOURCE_IDS["automation"],
                        "depends_on": [],
                        "proposed_config": copy.deepcopy(
                            F2_ELEVATED_AUTOMATION_CONFIG
                        ),
                    }
                ],
            )
            active_plan_id = elevated["plan_id"]
            assert elevated["policy_decision"]["policy_class"] == (
                "elevated_admin"
            )
            assert elevated["policy_decision"]["risk_delta"] == "moderate"
            assert elevated["policy_decision"][
                "physical_consequence"
            ] == "direct"
            assert elevated["policy_decision"][
                "required_acknowledgements"
            ] == ["plan_approval"]
            mutation_count = len(observed.mutations)
            elevated_pending = service.approve(
                elevated["plan_id"], elevated["plan_hash"]
            )
            elevated_approved = await _decide_f2_action(
                service,
                elevated,
                elevated_pending,
                principal=F2_ADMIN_A,
            )
            assert elevated_approved["status"] == "approved"
            assert elevated_approved["approval_action"] == "plan_approval"
            assert len(observed.mutations) == mutation_count
            elevated_applied = await service.apply(
                elevated["plan_id"], elevated["plan_hash"]
            )
            assert elevated_applied["status"] == "applied"
            assert len(observed.mutations) == mutation_count + 1
            _assert_exact_resource(
                "automation",
                RESOURCE_IDS["automation"],
                F2_ELEVATED_AUTOMATION_CONFIG,
                await gateway.read(
                    "automation", RESOURCE_IDS["automation"]
                ),
            )
            elevated_receipt = elevated_applied["operations"][0][
                "execution_receipt"
            ]
            assert elevated_receipt[
                "raw_approved_fingerprint"
            ] != elevated_receipt["raw_observed_fingerprint"]
            assert elevated_receipt[
                "normalized_approved_fingerprint"
            ] == elevated_receipt["normalized_observed_fingerprint"]
            assert elevated_receipt[
                "canonicalization_categories"
            ] == ["automation_action_service_alias"]
            assert elevated_receipt[
                "semantic_verification_result"
            ] == "matched"
            elevated_task = _assert_single_task_dispatch(
                service,
                elevated["plan_id"],
                elevated_applied["task_id"],
            )
            assert elevated_task["approval_reference"][
                "same_principal_confirmed"
            ] is None
            assert elevated_task["approval_reference"][
                "bound_plan_hash"
            ] == elevated["plan_hash"]
            assert elevated_task["approval_reference"][
                "policy_decision_hash"
            ] == elevated["policy_decision"]["policy_decision_hash"]
            assert elevated_task["approval_reference"][
                "required_acknowledgements"
            ] == ["plan_approval"]
            assert elevated_task["approval_reference"].get(
                "elevated_risk_acknowledgement"
            ) is None
            elevated_events = [
                event["event_type"]
                for event in elevated_task["lifecycle_events"]
            ]
            assert elevated_events.index("task_created") < (
                elevated_events.index("approval_consumed")
            ) < elevated_events.index("dispatch_attempted")
            traces_after = await fetch_normalized_trace_list(
                gateway.websocket_client.command,
                RESOURCE_IDS["automation"],
                known_secrets=(token,),
            )
            assert tuple(
                trace.run_id for trace in traces_after.headers
            ) == trace_ids_before
            elevated_duplicate = await service.apply(
                elevated["plan_id"], elevated["plan_hash"]
            )
            assert elevated_duplicate["status"] == "already_applied"
            assert elevated_duplicate["task_id"] == elevated_applied["task_id"]
            assert elevated_duplicate["task_reused"] is True
            assert len(observed.mutations) == mutation_count + 1
            elevated_task = _assert_single_task_dispatch(
                service,
                elevated["plan_id"],
                elevated_applied["task_id"],
            )
            assert sum(
                event["event_type"] == "duplicate_apply_prevented"
                for event in elevated_task["lifecycle_events"]
            ) == 1

            scenario = "safety_critical_owner_authoritative"
            active_operation_id = "safety_critical_automation_update"
            observed_mutation_baseline = len(observed.mutations)
            safety_critical = await service.create_configuration_plan(
                title="F2 disposable safety-critical plan",
                description=(
                    "Configure, but do not trigger, one safety-critical "
                    "future action."
                ),
                operations=[
                    {
                        "operation_id": (
                            "safety_critical_automation_update"
                        ),
                        "resource_type": "automation",
                        "action": "update",
                        "target_id": RESOURCE_IDS["automation"],
                        "depends_on": [],
                        "proposed_config": copy.deepcopy(
                            F2_PROHIBITED_AUTOMATION_CONFIG
                        ),
                    }
                ],
            )
            active_plan_id = safety_critical["plan_id"]
            safety_policy = safety_critical["policy_decision"]
            assert safety_policy["policy_class"] == "elevated_admin"
            assert safety_policy["risk_delta"] == "high"
            assert safety_policy["physical_consequence"] == (
                "safety_critical"
            )
            assert safety_policy["required_acknowledgements"] == [
                "plan_approval",
                "safety_critical_acknowledgement",
            ]
            assert safety_critical["approval_actionable"] is True
            safety_pending = service.approve(
                safety_critical["plan_id"], safety_critical["plan_hash"]
            )
            safety_approved = await _decide_f2_action(
                service,
                safety_critical,
                safety_pending,
                principal=F2_ADMIN_A,
            )
            assert safety_approved["status"] == "approval_pending"
            assert safety_approved["approval_action"] == (
                "safety_critical_acknowledgement"
            )
            safety_approved = await _decide_f2_action(
                service,
                safety_critical,
                safety_approved,
                principal=F2_ADMIN_A,
            )
            assert safety_approved["status"] == "approved"
            assert service.list_execution_tasks(
                plan_id=safety_critical["plan_id"]
            )["count"] == 0
            assert len(observed.mutations) == observed_mutation_baseline

            scenario = "uncertain_device_target_owner_authoritative"
            active_operation_id = "uncertain_device_target_update"
            observed_mutation_baseline = len(observed.mutations)
            uncertain_device_target = (
                await service.create_configuration_plan(
                    title="F2 disposable uncertain device-target plan",
                    description=(
                        "Disclose an uncertain future target while preserving "
                        "the exact configuration-write contract."
                    ),
                    operations=[
                        {
                            "operation_id": (
                                "uncertain_device_target_update"
                            ),
                            "resource_type": "automation",
                            "action": "update",
                            "target_id": RESOURCE_IDS["automation"],
                            "depends_on": [],
                            "proposed_config": copy.deepcopy(
                                F2_PROHIBITED_DEVICE_TARGET_AUTOMATION_CONFIG
                            ),
                        }
                    ],
                )
            )
            active_plan_id = uncertain_device_target["plan_id"]
            device_policy = uncertain_device_target["policy_decision"]
            assert device_policy["policy_class"] == "elevated_admin"
            assert device_policy["risk_delta"] == "high"
            assert device_policy["physical_consequence"] == (
                "safety_critical"
            )
            assert device_policy["required_acknowledgements"] == [
                "plan_approval",
                "safety_critical_acknowledgement",
            ]
            assert uncertain_device_target["approval_actionable"] is True
            device_pending = service.approve(
                uncertain_device_target["plan_id"],
                uncertain_device_target["plan_hash"],
            )
            device_approved = await _decide_f2_action(
                service,
                uncertain_device_target,
                device_pending,
                principal=F2_ADMIN_A,
            )
            assert device_approved["status"] == "approval_pending"
            assert device_approved["approval_action"] == (
                "safety_critical_acknowledgement"
            )
            device_approved = await _decide_f2_action(
                service,
                uncertain_device_target,
                device_approved,
                principal=F2_ADMIN_A,
            )
            assert device_approved["status"] == "approved"
            assert service.list_execution_tasks(
                plan_id=uncertain_device_target["plan_id"]
            )["count"] == 0
            assert len(observed.mutations) == observed_mutation_baseline

            scenario = "persisted_beta6_prohibited_upgrade"
            active_operation_id = "persisted_prohibited_automation_update"
            observed_mutation_baseline = len(observed.mutations)
            upgrade_health_baseline = service.health_summary()
            legacy_gateway = _LegacyAutomationCompatibilityGateway(gateway)
            historical_fixture_names = (
                "beta6_prohibited_superseded_contract_v2_a.json",
                "beta6_legacy_prohibited_expired_automation_a.json",
                "beta6_legacy_prohibited_expired_automation_b.json",
            )
            historical_records = []
            for fixture_name in historical_fixture_names:
                historical_fixture_path = (
                    ROOT / "tests" / "fixtures" / fixture_name
                )
                historical_bytes = historical_fixture_path.read_bytes()
                historical_value = json.loads(historical_bytes)
                active_plan_id = historical_value["plan_id"]
                if "contract_v2" in fixture_name:
                    assert historical_value["contract_version"] == 2
                    assert historical_value["operations"]
                    assert {
                        operation["execution_status"]
                        for operation in historical_value["operations"]
                    } == {"pending"}
                else:
                    assert "contract_version" not in historical_value
                    assert "operations" not in historical_value
                    assert historical_value["operation"] == (
                        "update_automation"
                    )
                    assert historical_value["target"]["target_type"] == (
                        "automation"
                    )
                    assert historical_value["status"] == "expired"
                historical_path = (
                    Path(directory) / "plans" / f"{active_plan_id}.json"
                )
                assert not historical_path.exists()
                historical_path.write_bytes(historical_bytes)
                historical_records.append(
                    (
                        active_plan_id,
                        historical_path,
                        historical_path.read_bytes(),
                    )
                )

            recovered = ChangeGovernanceService(
                service.repository,
                legacy_gateway,
                sensitive_values=(token,),
            )
            for historical_plan_id, _path, _before in historical_records:
                historical_public = recovered.get_plan(historical_plan_id)
                assert historical_public["status"] == "prohibited"
                assert historical_public["approval"]["state"] == (
                    "prohibited"
                )
                assert historical_public["approval_lifecycle"] == (
                    "prohibited"
                )
                assert historical_public["approval_bundle_state"] == (
                    "prohibited"
                )
                assert historical_public["approval_actionable"] is False
                assert historical_public[
                    "approval_challenge_created"
                ] is False
                assert historical_public["apply_allowed"] is False
                assert historical_public["next_required_operation"] is None
            assert recovered.list_plans(limit=100)["count"] >= len(
                historical_records
            )
            historical_listing = recovered.list_plans(
                status="prohibited", limit=100
            )
            prohibited_plan_ids = {
                item["plan_id"] for item in historical_listing["plans"]
            }
            assert all(
                historical_plan_id in prohibited_plan_ids
                for historical_plan_id, _path, _before in historical_records
            )
            assert historical_listing["partial"] is False
            assert historical_listing["projection_failure_count"] == 0
            awaiting_listing = recovered.list_plans(
                status="awaiting_approval", limit=100
            )
            awaiting_plan_ids = {
                item["plan_id"] for item in awaiting_listing["plans"]
            }
            assert all(
                historical_plan_id not in awaiting_plan_ids
                for historical_plan_id, _path, _before in historical_records
            )
            assert all(
                review["plan_id"]
                not in {
                    historical_plan_id
                    for historical_plan_id, _path, _before
                    in historical_records
                }
                for review in recovered.pending_external_reviews()
            )
            upgrade_health = recovered.health_summary()
            assert upgrade_health["prohibited_policy_decisions"] == (
                upgrade_health_baseline["prohibited_policy_decisions"]
                + len(historical_records)
            )
            assert upgrade_health["projection_failure_count"] == 0
            assert upgrade_health["policy_class_accounting_valid"] is True
            for counter in (
                "plans_awaiting_approval",
                "plans_requiring_approval",
                "pending_plan_approvals",
                "pending_elevated_acknowledgements",
                "pending_challenge_count",
            ):
                assert upgrade_health[counter] == upgrade_health_baseline[counter]
            for historical_plan_id, historical_path, persisted_before in (
                historical_records
            ):
                assert recovered.list_execution_tasks(
                    plan_id=historical_plan_id
                )["count"] == 0
                assert historical_path.read_bytes() == persisted_before
            assert len(observed.mutations) == observed_mutation_baseline
            return {
                "completed_scenarios": [
                    "standard_admin",
                    "elevated_admin",
                    "safety_critical_owner_authoritative",
                    "uncertain_device_target_owner_authoritative",
                    "persisted_beta6_prohibited_upgrade",
                    "persisted_beta6_legacy_expired_upgrade",
                ],
                "standard_task_id": standard_applied["task_id"],
                "elevated_task_id": elevated_applied["task_id"],
                "configuration_mutation_count": len(observed.mutations),
                "fallback_count": 0,
                "physical_actuation_observed": False,
            }
        except Exception as exc:
            # Capture persisted failure evidence before TemporaryDirectory
            # removes the plan and task repositories. Diagnostics are
            # best-effort and must never replace the primary exception.
            try:
                persisted_plan = (
                    service.repository.get(active_plan_id)
                    if active_plan_id is not None
                    else None
                )
                task = None
                if active_plan_id is not None:
                    task_list = service.list_execution_tasks(
                        plan_id=active_plan_id
                    )
                    if task_list["count"] == 1:
                        task = service.get_execution_task(
                            task_list["tasks"][0]["task_id"]
                        )
                setattr(
                    exc,
                    "contract_diagnostic",
                    _bounded_f2_failure_evidence(
                        scenario=scenario,
                        operation_id=active_operation_id,
                        plan=persisted_plan,
                        task=task,
                        observed_mutation_baseline=(
                            observed_mutation_baseline
                        ),
                        observed_mutation_count=len(observed.mutations),
                        error=exc,
                    ),
                )
            except Exception:
                # Preserve the original contract failure even if diagnostic
                # materialization itself cannot complete.
                pass
            if scenario in {
                "setup",
                "standard_admin",
                "elevated_admin",
                "safety_critical_owner_authoritative",
                "uncertain_device_target_owner_authoritative",
            }:
                setattr(exc, "contract_scenario", scenario)
            if isinstance(exc, KeyError) and exc.args:
                missing_key = exc.args[0]
                if (
                    isinstance(missing_key, str)
                    and 0 < len(missing_key) <= 64
                    and all(
                        character.isalnum() or character in "_-"
                        for character in missing_key
                    )
                ):
                    setattr(exc, "contract_missing_key", missing_key)
            raise
        finally:
            end_request(context)


async def _run_direct_update_contract(
    gateway: ConfigurationResourceGateway,
) -> None:
    """Update and reread all four governed resource adapters."""

    for resource_type in RESOURCE_ORDER:
        result = await gateway.update(
            resource_type,
            RESOURCE_IDS[resource_type],
            copy.deepcopy(UPDATE_CONFIGS[resource_type]),
        )
        if resource_type in {"automation", "script"}:
            assert result == {"result": "ok"}
        else:
            _assert_exact_resource(
                resource_type,
                RESOURCE_IDS[resource_type],
                UPDATE_CONFIGS[resource_type],
                result,
            )
        readback = await gateway.read(
            resource_type, RESOURCE_IDS[resource_type]
        )
        _assert_exact_resource(
            resource_type,
            RESOURCE_IDS[resource_type],
            UPDATE_CONFIGS[resource_type],
            readback,
        )


async def _assert_http_configuration_contract() -> None:
    """Prove the 2026.8 YAML-to-storage assumption without changing ports."""

    projection_code = (
        "import json,pathlib;"
        "root=json.loads(pathlib.Path('/config/.storage/http').read_text());"
        "data=root.get('data') if isinstance(root.get('data'),dict) else {};"
        "stable=data.get('stable') if isinstance(data.get('stable'),dict) else {};"
        "print(json.dumps({"
        "'version':root.get('version'),"
        "'server_port':data.get('server_port'),"
        "'has_yaml_migration_done':'yaml_migration_done' in data,"
        "'yaml_migration_done':data.get('yaml_migration_done'),"
        "'has_pending':'pending' in data,"
        "'pending':data.get('pending'),"
        "'has_stable':'stable' in data,"
        "'stable_server_port':stable.get('server_port'),"
        "'stable_error':stable.get('error')"
        "},sort_keys=True,separators=(',',':')))"
    )
    stored = json.loads(
        await _docker_command(
            "exec",
            HA_CONTRACT_CONTAINER,
            "python",
            "-c",
            projection_code,
        )
    )
    if EXPECTED_HA_VERSION == "2026.7.2":
        assert stored.get("version") == 1
        assert stored.get("server_port") == 8123
        assert stored.get("has_yaml_migration_done") is False
        assert stored.get("has_pending") is False
        assert stored.get("has_stable") is False
        return
    # HAMCP-437 (I2b): every Core other than the 2026.7.2 fixture writer needs a
    # reviewed binding; the retired 2026.8.x storage arm is gone.
    binding = _core_binding(EXPECTED_HA_VERSION)
    assert binding is not None
    expected_storage_version = binding.http_storage_version
    assert stored.get("version") == expected_storage_version
    assert stored.get("has_yaml_migration_done") is True
    assert stored.get("yaml_migration_done") is True
    assert stored.get("has_pending") is True
    assert stored.get("pending") is None
    assert stored.get("has_stable") is True
    assert stored.get("stable_server_port") == 8123
    assert stored.get("stable_error") is None


def _decode_tool_result(result: Any) -> dict[str, Any]:
    """Decode one bounded exact-upstream MCP tool response."""

    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and "result" not in structured:
        return structured
    for item in getattr(result, "content", ()):
        text = getattr(item, "text", None)
        if not isinstance(text, str) or len(text.encode("utf-8")) > 100_000:
            continue
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise RuntimeError("Exact upstream ha_get_device returned no bounded object")


async def _docker_command(*arguments: str, allow_failure: bool = False) -> str:
    """Run one bounded Docker command without exposing arguments or stderr."""

    if os.environ.get("CORE_EVIDENCE_HOST_MODE") == "local":
        from core_evidence_host import require_memory
        require_memory(("docker", *arguments))
    process = await asyncio.create_subprocess_exec(
        "docker",
        *arguments,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(process.communicate(), timeout=120)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise RuntimeError("A bounded disposable Docker operation timed out")
    if process.returncode != 0 and not allow_failure:
        raise RuntimeError("A bounded disposable Docker operation failed")
    return stdout.decode("utf-8", errors="replace")[:256]


@lane_diagnostics.checked("container_start", "upstream_start")
async def _start_exact_upstream(token: str, *, pull_policy=None, labels=(), environment_directory=None,
                                memory=None, verify_started=None) -> None:
    """Start the exact reviewed ha-mcp release against disposable HA only."""

    if not UPSTREAM_IMAGE:
        raise RuntimeError("The exact upstream image identity is required")
    if pull_policy not in (None, "never"):
        raise ValueError("Unsupported disposable pull policy")
    if pull_policy == "never" or memory is not None:
        from core_evidence_host import memory_bytes
        memory_bytes(memory)
    network = os.environ.get("HA_CONTRACT_NETWORK", "").strip()
    upstream_home_assistant_url = HA_URL
    upstream_host = "127.0.0.1"
    network_arguments = ["--network", "host"]
    if network:
        upstream_home_assistant_url = f"http://{HA_CONTRACT_CONTAINER}:8123"
        upstream_host = "0.0.0.0"
        network_arguments = [
            "--network",
            network,
            "--publish",
            f"127.0.0.1:{UPSTREAM_PORT}:{UPSTREAM_PORT}",
        ]
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="beta23-real-ha-upstream-",
        suffix=".env",
        dir=environment_directory,
        delete=False,
    ) as handle:
        environment_path = Path(handle.name)
        handle.write(f"HOMEASSISTANT_URL={upstream_home_assistant_url}\n")
        handle.write(f"HOMEASSISTANT_TOKEN={token}\n")
        handle.write(f"MCP_HOST={upstream_host}\n")
        handle.write(f"MCP_PORT={UPSTREAM_PORT}\n")
        handle.write(f"MCP_SECRET_PATH={UPSTREAM_SECRET_PATH}\n")
        # Exact ha-mcp 8.4.3 exposes this fixed, unauthenticated liveness
        # route only when explicitly enabled.  The disposable contract uses
        # it to separate container startup from MCP catalog admission without
        # issuing an upstream tool request or learning the secret path.
        handle.write("MCP_HEALTHZ=true\n")
        handle.write("HA_MCP_DISABLE_SETTINGS_UI=true\n")
    environment_path.chmod(0o600)
    try:
        await _docker_command(
            "run",
            "--detach",
            *(["--pull", "never"] if pull_policy == "never" else []),
            *(argument for label in labels for argument in ("--label", label)),
            *network_arguments,
            *(["--memory", memory] if memory is not None else []),
            "--name",
            UPSTREAM_CONTAINER,
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/home/mcpuser/.ha-mcp",
            "--env-file",
            str(environment_path),
            UPSTREAM_IMAGE,
            "ha-mcp-web",
        )
    finally:
        environment_path.unlink(missing_ok=True)

    # Local lanes verify actual published ports before any readiness request.
    # Existing Actions callers retain their startup and readiness semantics.
    if verify_started is not None:
        verify_started()

    timeout = aiohttp.ClientTimeout(total=2)
    health = harness_url(f"http://127.0.0.1:{UPSTREAM_PORT}/healthz")
    for _ in range(60):
        try:
            async with lane_session(timeout=timeout) as session:
                async with session.get(
                    health,
                    allow_redirects=False,
                ) as response:
                    refuse_redirect(response.status)
                    body = await response.content.read(257)
                    if (
                        response.status == 200
                        and len(body) <= 256
                        and json.loads(body) == {
                            "status": "ok",
                            "server": "ha-mcp",
                        }
                    ):
                        return
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError):
            pass
        await asyncio.sleep(1)
    raise RuntimeError("Exact upstream liveness did not become ready")


async def _remove_exact_upstream() -> None:
    """Remove only the named disposable exact-upstream container."""

    await _docker_command("rm", "-f", UPSTREAM_CONTAINER, allow_failure=True)


async def _call_exact_upstream_tool(
    tool_name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Call one exact public ha-mcp tool through the disposable transport."""

    endpoint = harness_url(f"http://127.0.0.1:{UPSTREAM_PORT}", UPSTREAM_SECRET_PATH)
    for _ in range(60):
        try:
            async with streamablehttp_client(endpoint) as (
                read_stream,
                write_stream,
                _session_id,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    initialized = await session.initialize()
                    assert initialized.serverInfo.name == "ha-mcp"
                    assert initialized.serverInfo.version == UPSTREAM_VERSION
                    return _decode_tool_result(
                        await session.call_tool(tool_name, arguments)
                    )
        except Exception:
            await asyncio.sleep(1)
    raise RuntimeError("Exact upstream tool did not become available")


async def _call_exact_upstream_get_device(device_id: str) -> dict[str, Any]:
    """Call public ha_get_device by the pre-migration composite ID."""

    return await _call_exact_upstream_tool(
        "ha_get_device", {"device_id": device_id}
    )


def _contains_exact_projection(value: Any, expected: str) -> bool:
    """Return whether one bounded decoded result contains an exact token."""

    if value == expected:
        return True
    if isinstance(value, dict):
        return any(
            _contains_exact_projection(item, expected)
            for pair in value.items()
            for item in pair
        )
    if isinstance(value, list):
        return any(_contains_exact_projection(item, expected) for item in value)
    return False


def _contains_exact_value(value: Any, key: str, expected: str) -> bool:
    """Return whether a nested configuration contains one exact key/value."""

    if isinstance(value, dict):
        return value.get(key) == expected or any(
            _contains_exact_value(item, key, expected) for item in value.values()
        )
    if isinstance(value, list):
        return any(_contains_exact_value(item, key, expected) for item in value)
    return False


_DEVICE_CONTRACT_SCENARIOS = frozenset(
    {
        "component_lookup",
        "composite_core_authority",
        "child_consumer_catalog",
        "child_consumer_ha_search",
        "child_device_registry",
        "child_effective_area",
        "child_entity",
        "dependency_index",
        "script_dependency",
        "direct_device_target",
        "impact_analysis",
        "helper_state_control",
        "persisted_references",
        "registry_shape",
        "split_projection",
        "upstream_device_identity",
        "upstream_device_shape",
        "upstream_entity_count",
        "upstream_entity_identity",
        "upstream_query_mode",
        "upstream_response_adapter",
        "upstream_success",
    }
)


def _assert_device_contract(
    condition: bool,
    scenario: str,
    *,
    missing_key: str | None = None,
    diagnostic: dict[str, object] | None = None,
) -> None:
    """Raise one bounded, stage-attributed device-contract assertion."""

    if scenario not in _DEVICE_CONTRACT_SCENARIOS:
        raise ValueError("Unknown device contract scenario")
    if condition:
        return
    error = AssertionError()
    setattr(error, "contract_scenario", scenario)
    if missing_key is not None:
        setattr(error, "contract_missing_key", missing_key)
    if diagnostic is not None:
        setattr(error, "contract_diagnostic", diagnostic)
    raise error


def _bounded_device_lookup_shape(payload: object) -> dict[str, object]:
    """Project only reviewed structural fields from one disposable lookup.

    The real-HA job needs enough evidence to review an upstream response-contract
    transition without ever printing a raw provider body.  Values are limited to
    the synthetic registry identifiers created by this disposable fixture plus
    field names, counts, and booleans.  Names, connections, identifiers, options,
    attributes, and arbitrary upstream values are deliberately excluded.
    """

    if not isinstance(payload, dict):
        return {"payload_type": type(payload).__name__}

    def bounded_token(value: object) -> str | None:
        return _bounded_diagnostic_token(
            value,
            maximum=128,
            punctuation="_-/.",
        )

    def entity_shape(value: object) -> dict[str, object]:
        if not isinstance(value, dict):
            return {"row_type": type(value).__name__}
        return {
            "fields": sorted(
                key
                for key in value
                if bounded_token(key) is not None
            )[:32],
            "entity_id": bounded_token(value.get("entity_id")),
            "device_id": bounded_token(value.get("device_id")),
            "config_entry_id": bounded_token(
                value.get("config_entry_id")
            ),
            "platform": bounded_token(value.get("platform")),
        }

    entities = payload.get("entities")
    projected_entities = (
        [entity_shape(item) for item in entities[:4]]
        if isinstance(entities, list)
        else []
    )
    device = payload.get("device")
    if isinstance(device, dict):
        device_entities = device.get("entities")
        config_entries = device.get("config_entries")
        projected_device: dict[str, object] = {
            "fields": sorted(
                key
                for key in device
                if bounded_token(key) is not None
            )[:48],
            "device_id": bounded_token(device.get("device_id")),
            "config_entries": [
                token
                for item in (
                    config_entries[:8]
                    if isinstance(config_entries, list)
                    else []
                )
                if (token := bounded_token(item)) is not None
            ],
            "entity_count": (
                len(device_entities)
                if isinstance(device_entities, list)
                else None
            ),
            "entities": (
                [entity_shape(item) for item in device_entities[:4]]
                if isinstance(device_entities, list)
                else []
            ),
        }
    else:
        projected_device = {"payload_type": type(device).__name__}

    return {
        "fields": sorted(
            key for key in payload if bounded_token(key) is not None
        )[:32],
        "success": payload.get("success")
        if isinstance(payload.get("success"), bool)
        else None,
        "queried_by": bounded_token(payload.get("queried_by")),
        "entity_count": payload.get("entity_count")
        if isinstance(payload.get("entity_count"), int)
        else None,
        "entities_length": len(entities)
        if isinstance(entities, list)
        else None,
        "entities": projected_entities,
        "device": projected_device,
    }


def _expected_device_response_adapter(
    *,
    home_assistant_version: str,
) -> str | None:
    """Return the adapter reviewed for the exact Home Assistant release."""

    if home_assistant_version == "2026.7.2" or _core_binding(home_assistant_version) is not None:
        return None
    try:
        return HA_DEVICE_ADAPTER_IDS_BY_HA_VERSION[home_assistant_version]
    except KeyError:
        raise ValueError(
            "Unsupported Home Assistant contract version"
        ) from None


async def _run_device_migration_contract(
    rest: HomeAssistantRestClient,
    websocket: HomeAssistantWebSocketClient,
    token: str,
) -> None:
    """Exercise registry, upstream lookup, dependency, and impact compatibility."""

    fixture = _load_device_fixture()
    old_device_id = str(fixture["old_composite_device_id"])
    entity_ids = [str(item) for item in fixture["entity_ids"]]
    config_entry_ids = {str(item) for item in fixture["config_entry_ids"]}
    primary_config_entry_id = fixture.get("primary_config_entry_id")
    _assert_device_contract(
        primary_config_entry_id is None
        or isinstance(primary_config_entry_id, str),
        "registry_shape",
    )
    _assert_device_contract(len(entity_ids) == 2, "registry_shape")
    _assert_device_contract(len(config_entry_ids) == 2, "registry_shape")

    devices = await websocket.command({"type": "config/device_registry/list"})
    entities = await websocket.command({"type": "config/entity_registry/list"})
    fixture_entities = [
        item
        for item in entities
        if isinstance(item, dict) and item.get("entity_id") in entity_ids
    ]
    _assert_device_contract(len(fixture_entities) == 2, "registry_shape")
    _assert_device_contract(
        {
            str(item.get("config_entry_id")) for item in fixture_entities
        }
        == config_entry_ids,
        "registry_shape",
    )

    if EXPECTED_HA_VERSION == "2026.7.2":
        expected_device_ids = {old_device_id}
        composite = next(
            item
            for item in devices
            if isinstance(item, dict) and item.get("id") == old_device_id
        )
        _assert_device_contract(
            set(composite.get("config_entries", ())) == config_entry_ids,
            "registry_shape",
        )
        _assert_device_contract(
            composite.get("primary_config_entry") == primary_config_entry_id,
            "registry_shape",
        )
    else:
        # HAMCP-437 (I2b): the 2026.8.x split-projection arm is retired. The
        # migration contract has no reviewed shape for any other Core without a
        # binding, so it refuses here.
        _assert_device_contract(False, "split_projection")
    _assert_device_contract(
        {str(item.get("device_id")) for item in fixture_entities}
        == expected_device_ids,
        "split_projection",
    )

    component_lookup = await websocket.command(
        {
            "type": "ha_mcp_tools/device_get",
            "device_id": old_device_id,
            "include_entities": True,
        }
    )
    component_device = component_lookup.get("device")
    _assert_device_contract(
        isinstance(component_device, dict), "component_lookup"
    )
    _assert_device_contract(
        component_device.get("id") == old_device_id, "component_lookup"
    )
    _assert_device_contract(
        {
            str(item.get("entity_id"))
            for item in component_lookup.get("entities", ())
            if isinstance(item, dict)
        }
        == set(entity_ids),
        "component_lookup",
    )

    automation = await rest.request(
        "GET", rest_path("/config/automation/config/{}", MIGRATION_AUTOMATION_ID)
    )
    _assert_device_contract(
        _contains_exact_value(automation, "device_id", old_device_id),
        "persisted_references",
    )
    _assert_device_contract(
        _contains_exact_value(automation, "entity_id", entity_ids[0]),
        "persisted_references",
    )
    await websocket.command(
        {
            "type": "call_service",
            "domain": "switch",
            "service": "turn_on",
            "service_data": {},
            "target": {"device_id": old_device_id},
        }
    )
    for entity_id in entity_ids:
        state = await rest.request("GET", rest_path("/states/{}", entity_id, kinds=("entity_id",)))
        _assert_device_contract(
            state.get("state") == "on", "direct_device_target"
        )
    await websocket.command(
        {
            "type": "call_service",
            "domain": "switch",
            "service": "turn_off",
            "service_data": {},
            "target": {"device_id": old_device_id},
        }
    )
    for entity_id in entity_ids:
        state = await rest.request("GET", rest_path("/states/{}", entity_id, kinds=("entity_id",)))
        _assert_device_contract(
            state.get("state") == "off", "direct_device_target"
        )

    await _start_exact_upstream(token)
    raw_upstream_lookup = await _call_exact_upstream_get_device(old_device_id)
    core_read_authorizations = 0

    def authorize_disposable_core_read() -> None:
        nonlocal core_read_authorizations
        core_read_authorizations += 1

    upstream_lookup, response_adapter = (
        await adapt_ha_get_device_composite_result(
            raw_upstream_lookup,
            arguments={"device_id": old_device_id},
            upstream_version=UPSTREAM_VERSION,
            rest_client=rest,
            websocket_client=websocket,
            authorize_core_read=authorize_disposable_core_read,
        )
    )
    print(
        "Composite device contract evidence: "
        + json.dumps(
            {
                "model": "composite-device-response-contract-v1",
                "home_assistant_version": EXPECTED_HA_VERSION,
                "upstream_version": UPSTREAM_VERSION,
                "requested_device_id": old_device_id,
                "expected_entity_ids": entity_ids,
                "expected_split_device_ids": sorted(expected_device_ids),
                "expected_entity_count": len(entity_ids),
                "response_adapter": response_adapter,
                "raw_lookup": _bounded_device_lookup_shape(
                    raw_upstream_lookup
                ),
                "adapted_lookup": _bounded_device_lookup_shape(
                    upstream_lookup
                ),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    expected_adapter = _expected_device_response_adapter(
        home_assistant_version=EXPECTED_HA_VERSION,
    )
    _assert_device_contract(
        core_read_authorizations == (3 if expected_adapter is not None else 0),
        "composite_core_authority",
    )
    _assert_device_contract(
        response_adapter == expected_adapter, "upstream_response_adapter"
    )
    _assert_device_contract(
        upstream_lookup.get("success") is True, "upstream_success"
    )
    _assert_device_contract(
        upstream_lookup.get("queried_by") == "device_id",
        "upstream_query_mode",
    )
    upstream_device = upstream_lookup.get("device")
    _assert_device_contract(
        isinstance(upstream_device, dict), "upstream_device_shape"
    )
    _assert_device_contract(
        upstream_device.get("device_id") == old_device_id,
        "upstream_device_identity",
    )
    _assert_device_contract(
        upstream_lookup.get("entity_count") == 2,
        "upstream_entity_count",
    )
    _assert_device_contract(
        {
            str(item.get("entity_id"))
            for item in upstream_lookup.get("entities", ())
            if isinstance(item, dict)
        }
        == set(entity_ids),
        "upstream_entity_identity",
    )

    index = DependencyIndex(
        DirectHaDependencyProvider(rest, websocket),
        soft_ttl_seconds=60,
        hard_ttl_seconds=120,
    )
    dependency = await EntityDependencyAnalysisService(index).analyze(
        entity_id=entity_ids[0],
        detail_level="evidence",
        source_types=["automation"],
        refresh_index=True,
    )
    _assert_device_contract(
        dependency.data["target"]["device_id"] in expected_device_ids,
        "dependency_index",
    )
    _assert_device_contract(
        dependency.data["overview"]["dependency_status"] == "referenced",
        "dependency_index",
    )
    _assert_device_contract(
        any(
            item.get("source_id") == MIGRATION_AUTOMATION_ID
            for item in dependency.data["findings"]
        ),
        "dependency_index",
    )

    impact = await ChangeImpactAnalysisService(
        DirectHaImpactProvider(
            index,
            rest,
            websocket,
            ha_token=token,
        )
    ).analyze(
        entity_id=entity_ids[0],
        operation="disable_entity",
        include_indirect=False,
        source_types=["automation"],
        detail_level="evidence",
    )
    _assert_device_contract(
        impact.data["target_entity_summary"]["device_id"]
        in expected_device_ids,
        "impact_analysis",
    )
    rules = {item["rule_id"] for item in impact.data["findings"]}
    _assert_device_contract(
        "direct_automation_reference" in rules, "impact_analysis"
    )
    _assert_device_contract(
        "device_registry_relationship" in rules, "impact_analysis"
    )
    _assert_device_contract(
        "disable_runtime_availability_risk" in rules, "impact_analysis"
    )


def _script_dependency_files(root: Path, action: str) -> str:
    """Create/restore only owned synthetic package/blueprint files in disposable HA."""
    import hashlib
    import yaml

    config = root / "configuration.yaml"
    backup = root / ".script-dependency-contract-original.yaml"
    blueprint = root / "blueprints/script/dependency_contract/entities.yaml"
    addition = b'''\nhomeassistant:
  packages:
    script_dependency_contract:
      script:
        script_dependency_contract_package:
          alias: Script dependency package fixture
          mode: single
          sequence:
            - condition: state
              entity_id: input_boolean.script_dependency_missing_target
              state: "on"
'''
    blueprint_text = '''blueprint:
  name: Synthetic script dependency fixture
  domain: script
  input:
    target:
      selector:
        entity: {}
sequence:
  - condition: state
    entity_id: !input target
    state: "on"
'''
    if action == "prepare":
        original = config.read_bytes()
        parsed = yaml.load(original, Loader=yaml.BaseLoader)
        if (not isinstance(parsed, dict) or "homeassistant" in parsed
                or backup.exists() or blueprint.exists()):
            raise RuntimeError("Disposable script fixture would overwrite existing data")
        with backup.open("xb") as handle:
            handle.write(original)
        try:
            blueprint.parent.mkdir(parents=True, exist_ok=True)
            with blueprint.open("x") as handle:
                handle.write(blueprint_text)
            config.write_bytes(original + addition)
        except BaseException:
            config.write_bytes(original)
            blueprint.unlink(missing_ok=True)
            backup.unlink()
            raise
    elif action == "restore":
        original = backup.read_bytes()
        if config.read_bytes() != original + addition or blueprint.read_text() != blueprint_text:
            raise RuntimeError("Disposable script fixture changed unexpectedly; preserve backup")
        config.write_bytes(original)
        assert config.read_bytes() == original
        blueprint.unlink()
        backup.unlink()
    else:
        raise ValueError("Unknown disposable fixture file operation")
    return hashlib.sha256(original).hexdigest()


class _ScriptDependencyReadCapture:
    """Feature-boundary calls, not a claim of an upstream network/wire capture."""

    def __init__(self, rest, websocket, transport=None):
        # ``transport`` is unused: no upstream read is forwarded (HAMCP-592).
        self.rest = rest
        self.websocket = websocket
        self.calls = []
        self.violations = []

    async def request(self, method, path, *args, **kwargs):
        if method != "GET":
            self.violations.append("REST write")
            raise AssertionError("Script dependency feature attempted a REST write")
        self.calls.append(("rest", method, path))
        return await self.rest.request(method, path, *args, **kwargs)

    # Read-only registry lists: the entity index, label targets and the
    # HAMCP-209 effect-display membership reads (device, area, floor, label).
    REVIEWED_WEBSOCKET_COMMANDS = frozenset({
        "config/entity_registry/list",
        "config/device_registry/list",
        "config/area_registry/list",
        "config/floor_registry/list",
        "config/label_registry/list",
    })

    # HAMCP-592: the native stored-script read (get_script_config) resolves the
    # storage key from the script's own registry row, one entity per frame.
    NATIVE_SCRIPT_READ_COMMANDS = frozenset({"config/entity_registry/get_entries"})

    async def command(self, payload):
        if payload.get("type") in self.NATIVE_SCRIPT_READ_COMMANDS:
            ids = payload.get("entity_ids")
            if (set(payload) != {"type", "entity_ids"} or not isinstance(ids, list)
                    or len(ids) != 1 or not isinstance(ids[0], str)):
                self.violations.append("unreviewed WebSocket command shape")
                raise AssertionError("Script dependency feature attempted an unreviewed registry read shape")
            self.calls.append(("websocket", payload["type"], ids[0]))
            return await self.websocket.command(payload)
        if payload.get("type") not in self.REVIEWED_WEBSOCKET_COMMANDS:
            self.violations.append("unreviewed WebSocket command")
            raise AssertionError("Script dependency feature attempted an unreviewed WebSocket command")
        self.calls.append(("websocket", payload["type"]))
        return await self.websocket.command(payload)

    async def execute_read(self, tool_name, arguments, **kwargs):
        # HAMCP-592 (Q-I): stored scripts are read natively. Any upstream read,
        # ha_config_get_script included, is a violation and is never sent.
        self.calls.append(("upstream", "ha_config_get_script" if tool_name == "ha_config_get_script" else "other"))
        self.violations.append("upstream read")
        raise AssertionError("Script dependency feature attempted an upstream read")


async def _remove_disposable_script_package_entry(rest, websocket, rows, key, entity):
    """Remove one unloaded owned package entry, including Core's restored placeholder."""
    matches = [row for row in rows if row.get("unique_id") == key and row.get("platform") == "script"]
    assert len(matches) <= 1
    if not matches:
        return rows
    assert isinstance(entity, str) and matches[0]["entity_id"] == entity
    states = await rest.request("GET", rest_path("/states"))
    observed = [row for row in states if row.get("entity_id") == entity]
    assert len(observed) <= 1
    if observed:
        # Exact Core async_remove retains this unavailable/restored placeholder
        # for enabled registry entries after unloading the package configuration.
        state = observed[0]
        assert (state.get("state") == "unavailable" and isinstance(state.get("attributes"), dict)
                and state["attributes"].get("restored") is True)
    await websocket.command({"type": "config/entity_registry/remove", "entity_id": entity})
    for _ in range(10):
        states = await rest.request("GET", rest_path("/states"))
        if entity not in {row.get("entity_id") for row in states}:
            break
        await asyncio.sleep(0.1)
    assert entity not in {row.get("entity_id") for row in states}
    return await websocket.command({"type": "config/entity_registry/list"})


async def _run_script_dependency_contract(configured, core_runtime, read_gateway):
    """Exact disposable Core/native-read success, limitations, fault isolation and cleanup."""
    import inspect
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import patch

    from ha_mcp_engineering.tools import compatibility, script_config

    rest = HomeAssistantRestClient(configured)
    websocket = HomeAssistantWebSocketClient(configured)
    prefix = "script_dependency_contract_"
    names = ("normal", "renamed", "disabled", "blueprint", "template")
    keys = [prefix + name for name in names]
    package_key = prefix + "package"
    all_keys = {*keys, package_key}
    target = "input_boolean.script_dependency_missing_target"
    body = {"alias": "Script dependency disposable fixture", "mode": "single",
            "sequence": [{"condition": "state", "entity_id": target, "state": "on"}]}
    bodies = {key: copy.deepcopy(body) for key in keys}
    bodies[keys[3]] = {"alias": "Script dependency blueprint fixture",
                      "use_blueprint": {"path": "dependency_contract/entities.yaml", "input": {"target": target}}}
    bodies[keys[4]]["sequence"].append({"condition": "template", "value_template":
        "{{ states(states('input_text.script_dependency_selector')) == 'on' }}"})
    # Stored service names survive registry entity renaming. These are inert
    # configuration fixtures: no script is ever run by this diagnostic lane.
    bodies[keys[0]]["sequence"].append({"action": f"script.{keys[1]}"})
    bodies[keys[4]]["sequence"].append({"action": "script.turn_on", "target": {
        "entity_id": f"script.{keys[0]}"}})
    created = []
    files_prepared = False
    original_hash = None
    stage = "inventory_preflight"
    identities = {}
    runtime = DependencyAnalysisRuntime()
    file_program = "from pathlib import Path\n" + inspect.getsource(_script_dependency_files)

    async def fixture_files(action):
        # Emit only a digest or exception class; never raw exception text/paths.
        program = file_program + (
            "\nimport json\ntry:\n"
            f"    print(json.dumps({{'sha256': _script_dependency_files(Path('/config'), {action!r})}}))\n"
            "except Exception as exc:\n"
            "    print(json.dumps({'failure_type': type(exc).__name__}))\n"
        )
        outcome = json.loads(await _docker_command(
            "exec", HA_CONTRACT_CONTAINER, "python", "-c", program))
        if "sha256" not in outcome:
            error = RuntimeError("Disposable script file operation failed")
            failure_type = outcome.get("failure_type")
            allowed = {"RuntimeError", "FileNotFoundError", "PermissionError", "ModuleNotFoundError", "AttributeError"}
            setattr(error, "contract_diagnostic", {
                "file_operation": action,
                "failure_type": failure_type if failure_type in allowed else "other",
            })
            raise error
        return outcome["sha256"]

    def script_coverage(result):
        return next(row for row in result.data["source_coverage"] if row["source_type"] == "script")

    try:
        existing = await websocket.command({"type": "config/entity_registry/list"})
        if any(item.get("unique_id") in all_keys for item in existing):
            raise RuntimeError("Script dependency fixture identity already exists")
        stage = "file_prepare"
        original_hash = await fixture_files("prepare")
        assert len(original_hash) == 64
        files_prepared = True
        stage = "stored_fixture_create"
        for key in keys:
            # Track attempted creation, including an uncertain response, for cleanup.
            created.append(key)
            await rest.request("POST", rest_path("/config/script/config/{}", key), bodies[key])
        stage = "fixture_reload"
        # Reload and registry changes are disposable setup, outside feature capture.
        await harness_request(rest.settings, "POST", "/services/script/reload", {})
        stage = "registry_identity_readback"
        for _ in range(30):
            entries = await websocket.command({"type": "config/entity_registry/list"})
            identities = {row["unique_id"]: row["entity_id"] for row in entries
                          if row.get("platform") == "script" and row.get("unique_id") in all_keys}
            if len(identities) == len(all_keys):
                break
            await asyncio.sleep(1)
        assert len(identities) == len(all_keys), "Disposable script identities did not load"
        stage = "rename_and_disable"
        renamed = "script.script_dependency_contract_new_name"
        await websocket.command({"type": "config/entity_registry/update",
                                 "entity_id": identities[keys[1]], "new_entity_id": renamed})
        identities[keys[1]] = renamed
        await websocket.command({"type": "config/entity_registry/update",
                                 "entity_id": identities[keys[2]], "disabled_by": "user"})
        for _ in range(30):
            states = await rest.request("GET", rest_path("/states"))
            if identities[keys[2]] not in {row.get("entity_id") for row in states}:
                break
            await asyncio.sleep(1)
        assert identities[keys[2]] not in {row.get("entity_id") for row in states}
        assert identities[package_key] in {row.get("entity_id") for row in states}
        stage = "stored_configuration_readback"
        for key in keys:
            readback = await rest.request("GET", rest_path("/config/script/config/{}", key))
            for field in ("sequence", "use_blueprint"):
                if field in bodies[key]:
                    assert readback[field] == bodies[key][field]
        services = await rest.request("GET", rest_path("/services"))
        script_services = next(row["services"] for row in services if row["domain"] == "script")
        assert keys[1] in script_services
        assert renamed.split(".", 1)[1] not in script_services
        capture = _ScriptDependencyReadCapture(rest, websocket)
        runtime.configure(capture, capture, secret=configured.ha_token, core_runtime=core_runtime)
        service = runtime.require()
        # HAMCP-592 (Q-I): the production native stored-script reader, composed as
        # application.py composes it, on this lane's Core runtime and captured clients.
        native_audit = []

        def native_reader():
            return script_config.script_dependency_reader(audit=SimpleNamespace(write=native_audit.append))

        def script_reads():
            return [call for call in capture.calls if call[:2] == ("rest", "GET")
                    and str(call[2]).startswith("/config/script/config/")]

        def package_read_observed():
            # The stored read under the package key, after its registry row was read.
            return (("rest", "GET", rest_path("/config/script/config/{}", package_key)) in capture.calls
                    and ("websocket", "config/entity_registry/get_entries", identities.get(package_key))
                    in capture.calls)

        service.index.provider.script_reader_factory = native_reader
        with (patch.object(compatibility, "CORE_READMISSION", core_runtime),
              patch.object(compatibility, "REST_CLIENT", capture),
              patch.object(compatibility, "WEBSOCKET_CLIENT", capture),
              # No upstream read may be sent: the capture refuses and records any.
              patch.object(read_gateway._transport, "execute_read", capture.execute_read)):
            # The failure reporter never prints assertion text, so a failing check
            # below carries a bounded contract_diagnostic instead: its name plus
            # counts, booleans, coverage identifiers and fixture keys only.
            check, result, graph = "analyze", None, None
            label = r"[a-z0-9_+.-]{1,96}"

            def observed():
                view = {"script_check": check}
                try:
                    view["violations"] = len(capture.violations)
                    view["upstream_reads"] = sum(1 for call in capture.calls if call[0] == "upstream")
                    view["native_script_reads"] = len(script_reads())
                    view["registry_row_reads"] = sum(
                        1 for call in capture.calls if call[:2] == ("websocket", "config/entity_registry/get_entries"))
                    view["native_audit_events"] = len(native_audit)
                    view["package_read_call"] = package_read_observed()
                    if result is not None:
                        rows = result.data.get("findings", [])
                        view["findings_total"] = len(rows)
                        # Per fixture key: [findings, identity matches, full matches].
                        view["findings"] = {
                            key.removeprefix(prefix): [
                                sum(1 for item in rows if item.get("source_id") == key),
                                sum(1 for item in rows if item.get("source_id") == key
                                    and item.get("source_entity_id") == identities.get(key)),
                                sum(1 for item in rows if item.get("source_id") == key
                                    and item.get("source_entity_id") == identities.get(key)
                                    and item.get("config_path") == ("$.use_blueprint.input.target"
                                                                    if key == keys[3] else "$.sequence[0].entity_id")),
                            ] for key in (*keys, package_key)}
                        for row in result.data.get("source_coverage", []):
                            if row.get("source_type") not in {"script", "blueprint"}:
                                continue
                            policy = row.get("policy") if isinstance(row.get("policy"), str) else ""
                            counts = re.search(r"loaded=(\d{1,6}); stored=(\d{1,6})", policy)
                            view["coverage_" + row["source_type"]] = {
                                "provider": row.get("provider") if re.fullmatch(label, str(row.get("provider"))) else "other",
                                "completeness": row.get("completeness") if re.fullmatch(label, str(row.get("completeness"))) else "other",
                                "fallback_occurred": row.get("fallback_occurred") is True,
                                "failed_item_count": int(row.get("failed_item_count", -1)),
                                "evidence_count": int(row.get("evidence_count", -1)),
                                "public_warnings": len(row.get("warnings", [])),
                                **({"loaded": int(counts[1]), "stored": int(counts[2])} if counts else {}),
                                "stored_fallback_reasons": dict(
                                    (name, int(count)) for name, count in
                                    re.findall(r"([a-z0-9_]{1,64})=(\d{1,6})", policy.partition("stored fallback reasons:")[2])[:8]),
                            }
                    scripts = service.index.snapshot.script_diagnostics if service.index.snapshot else None
                    if scripts is not None:
                        view["dynamic_template"] = any(item.source_id == keys[4] for item in scripts.dynamic_references)
                        # Internal warnings, unbounded by the public 10-entry cut.
                        view["warning_keys"] = dict(
                            (match[1], int(match[2])) for match in (
                                re.fullmatch(r"([a-z0-9_]{1,64}): (\d{1,9})", text) for text in scripts.coverage.warnings)
                            if match)
                        view["call_gap_keys"] = dict(
                            (match[1], int(match[2])) for match in (
                                re.fullmatch(r"([a-z0-9_]{1,64}): (\d{1,9})", text) for text in scripts.call_gaps)
                            if match)
                        view["source_providers"] = {
                            key.removeprefix(prefix): provider if re.fullmatch(label, str(provider)) else "other"
                            for key, provider in scripts.source_providers if key in all_keys}
                    if graph is not None:
                        rows = graph.data.get("findings", [])
                        view["graph"] = {
                            "partial": bool(graph.partial),
                            "cache_hit": graph.data.get("index", {}).get("cache_hit") is True,
                            "fallback_occurred": (lambda value: value if isinstance(value, bool) else "other")(
                                graph.data.get("script_call_graph", {}).get("fallback_occurred")),
                            # Per fixture key: up to four [depth, direct, evidence_path length].
                            **{key.removeprefix(prefix): [
                                [int(item.get("depth", -1)), item.get("direct") is True, len(item.get("evidence_path", []))]
                                for item in rows if item.get("source_id") == key][:4] for key in keys},
                        }
                except Exception as error:
                    view["observation_failure"] = type(error).__name__
                for optional in ("call_gap_keys", "warning_keys", "graph", "findings"):
                    if len(json.dumps(view, separators=(",", ":"))) <= 2000:
                        break
                    view.pop(optional, None)
                return view

            try:
                stage = "useful_script_analysis"
                check = "native_reader_admitted"
                assert native_reader() is not None
                check = "analyze"
                result = await service.analyze(entity_id=target, source_types=["automation", "blueprint", "script"], detail_level="evidence")
                findings = result.data["findings"]
                for key in keys:
                    check = "finding_" + key.removeprefix(prefix)
                    path = "$.use_blueprint.input.target" if key == keys[3] else "$.sequence[0].entity_id"
                    assert any(item["source_id"] == key and item["source_entity_id"] == identities[key]
                               and item["config_path"] == path for item in findings), key
                check = "package_not_found"
                assert not any(item["source_id"] == package_key for item in findings)
                diagnostic = service.index.snapshot.script_diagnostics
                check = "dynamic_template_reference"
                assert any(item.source_id == keys[4] for item in diagnostic.dynamic_references)
                coverage = script_coverage(result)
                check = "coverage_provider"
                assert coverage["provider"] == "direct_ha_api"
                check = "coverage_partial_no_fallback"
                assert coverage["completeness"] == "partial" and not coverage["fallback_occurred"]
                check = "coverage_failed_items"
                assert coverage["failed_item_count"] >= 2  # package read gap + unexpanded blueprint
                check = "blueprint_body_warning"
                assert "script_blueprint_body_unresolved: 1" in coverage["warnings"]
                check = "blueprint_evidence_zero"
                assert next(row for row in result.data["source_coverage"] if row["source_type"] == "blueprint")["evidence_count"] == 0
                check = "package_read_call"
                assert package_read_observed()
                check = "no_upstream_read"
                assert not any(call[0] == "upstream" for call in capture.calls)
                check = "native_read_audit"
                assert len(native_audit) == len(script_reads()) >= len(keys) + 1
                assert all(event["event"] == "dependency_script_read" and event["provider"] == "direct_ha_api"
                           and event["native_tool"] == "get_script_config" for event in native_audit)
                stage = "script_call_paths"
                check = "graph_analyze"
                graph = await service.analyze(entity_id=target, source_types=["script"],
                                              include_indirect=True, max_depth=3, detail_level="evidence")
                check = "graph_indirect_normal"
                assert any(item["source_id"] == keys[0] and item["depth"] == 2
                           and not item["direct"] for item in graph.data["findings"])
                check = "graph_depth3_template"
                assert any(item["source_id"] == keys[4] and item["depth"] == 3
                           and len(item["evidence_path"]) == 3 for item in graph.data["findings"])
                check = "graph_partial_cache_hit"
                assert graph.partial and graph.data["index"]["cache_hit"]
                check = "graph_no_fallback"
                assert graph.data["script_call_graph"]["fallback_occurred"] is False
            except AssertionError as error:
                setattr(error, "contract_diagnostic", observed())
                raise
            shared_findings = tuple(service.index.snapshot.findings)
            shared_obligations = tuple(service.index.snapshot.obligations)

            # Fault injection follows a real admitted read; no admission is fabricated.
            def mismatched_reader():
                reader = native_reader()
                assert reader is not None
                async def read(entity):
                    response = await reader.read(entity)
                    if entity == identities[keys[0]] and response.get("success"):
                        response = copy.deepcopy(response)
                        response["data"]["script_id"] = "synthetic_wrong_key"
                    return response
                return replace(reader, read=read)

            stage = "identity_mismatch_injection"
            service.index.provider.script_reader_factory = mismatched_reader
            runtime.invalidate("disposable_script_identity_fault")
            mismatch = await service.analyze(entity_id=target, source_types=["script"], detail_level="evidence")
            assert not any(item["source_id"] == keys[0] for item in mismatch.data["findings"])
            assert any(item["source_id"] == keys[1] for item in mismatch.data["findings"])
            assert "script_response_incomplete_or_identity_mismatch: 1" in script_coverage(mismatch)["warnings"]

            stage = "provider_loss_injection"
            before_loss = len(script_reads())
            service.index.provider.script_reader_factory = lambda: None
            runtime.invalidate("disposable_script_provider_loss")
            lost = await service.analyze(entity_id=target, source_types=["script"], detail_level="evidence")
            assert script_coverage(lost)["completeness"] == "unavailable" and not lost.data["findings"]
            assert len(script_reads()) == before_loss
            assert tuple(service.index.snapshot.findings) == shared_findings
            assert tuple(service.index.snapshot.obligations) == shared_obligations
            stage = "provider_recovery"
            # Restore the real factory and prove useful recovery through the same route.
            service.index.provider.script_reader_factory = native_reader
            runtime.invalidate("disposable_script_provider_restored")
            recovered = await service.analyze(entity_id=target, source_types=["script"], detail_level="evidence")
            assert any(item["source_id"] == keys[0] for item in recovered.data["findings"])
        stage = "read_capture_verification"
        assert not capture.violations
        assert all(any(call[0] == family for call in capture.calls) for family in ("rest", "websocket"))
        assert not any(call[0] == "upstream" for call in capture.calls)
    except Exception as exc:
        setattr(exc, "contract_scenario", "script_dependency")
        diagnostic = getattr(exc, "contract_diagnostic", {})
        setattr(exc, "contract_diagnostic", {**diagnostic, "script_stage": stage})
        raise
    finally:
        await runtime.shutdown()
        cleanup_errors = []
        for key in reversed(created):
            try:
                await rest.request("DELETE", rest_path("/config/script/config/{}", key))
            except Exception:
                cleanup_errors.append("stored_script_cleanup_failed")
        if files_prepared:
            try:
                assert await fixture_files("restore") == original_hash
            except Exception:
                cleanup_errors.append("fixture_file_restoration_failed")
        if created or files_prepared:
            try:
                await harness_request(rest.settings, "POST", "/services/script/reload", {})
                remaining = await websocket.command({"type": "config/entity_registry/list"})
                # Core removes package runtime entities on reload, but preserves
                # their registry entries. Delete only this fixture's captured entry.
                remaining = await _remove_disposable_script_package_entry(
                    rest, websocket, remaining, package_key, identities.get(package_key))
                assert not any(row.get("unique_id") in all_keys and row.get("platform") == "script" for row in remaining)
            except Exception:
                cleanup_errors.append("script_registry_cleanup_failed")
        if cleanup_errors:
            error = RuntimeError("Disposable script cleanup failed")
            setattr(error, "contract_scenario", "script_dependency")
            setattr(error, "contract_diagnostic", {"script_stage": stage, "cleanup_failures": cleanup_errors})
            raise error
    assert all(core_runtime.health_snapshot()[name] == 0 for name in (
        "issued_lease_count", "active_commit_count", "fallback_count"))
    print(json.dumps({"script_dependency_contract": "PASS", "stored_script_fixtures": len(keys),
                      "package_only_fixtures": 1, "core": EXPECTED_HA_VERSION, "upstream": UPSTREAM_VERSION,
                      "script_execution": False, "feature_boundary_read_capture": True,
                      "renamed_service_and_three_edge_call_paths": "PASS",
                      "injected_faults": ["canonical_key_mismatch", "provider_unavailable"],
                      "provider_recovery": "PASS", "file_and_registry_cleanup": "PASS"}))

def _expected_device_registry_schema(
    home_assistant_version: str | None = None,
) -> DeviceRegistrySchema:
    """Return the reviewed device-registry wire schema for one exact release."""

    version = EXPECTED_HA_VERSION if home_assistant_version is None else home_assistant_version
    binding = _core_binding(version)
    if binding is not None and binding.device_registry == "child_device_name_parts":
        return DeviceRegistrySchema.CHILD_DEVICE_NAME_PARTS
    return DeviceRegistrySchema.CHILD_DEVICES


def _core_lane_bindings():
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import core_lane_bindings

    return core_lane_bindings


def _core_binding(version: str):
    """The exact reviewed Core binding (scripts/core_lane_bindings.py), or None."""

    return _core_lane_bindings().reviewed_core_binding(version)


def _core_test_authority(version: str) -> bool:
    """Exact releases whose disposable lane admits CI-only ephemeral Core authority."""

    return _core_lane_bindings().reviewed_lane_binding(version) is not None


def _alarmo_slot_required(version: str) -> bool:
    """Alarmo follows every non-empty support-window Core slot (HAMCP-159)."""

    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    from core_release_evidence import context
    if context(version) is not None:
        return True
    import support_window

    window = support_window.load()
    return any(window["core"][slot]["version"] == version
               for slot in support_window.core_slots(window, support_window.ALARMO_SLOTS))


def _device_contract_phase(version: str) -> str:
    """The one device-contract route for ``version`` (HAMCP-159).

    A version that any support-window slot advertises Alarmo for always takes the
    child contract, which is the only path that runs the Alarmo and baseline
    acceptance; the migration contract is unreachable for it. Window validation
    already refused any slot Core without a reviewed binding, and the child
    contract itself fails closed on a missing binding.
    """

    if _alarmo_slot_required(version) or _core_binding(version) is not None:
        return CHILD_CONTRACT_PHASE
    return MIGRATION_CONTRACT_PHASE


async def _call_native_search(
    configured: Settings,
    core_runtime: CoreRuntime,
    read_gateway: UpstreamReadGateway,
    arguments: dict[str, Any],
) -> str:
    """Run Engineering's native ``ha_search`` once (HAMCP-501 W6).

    Composed as ``application.py`` composes it. The call holds its own
    Core lease for the static route's exact requirements, committed on
    the first dispatch and revalidated before each later one, as the
    authenticated gateway does (D5). Flow-helper rows are native (HAMCP-643):
    no page reader is wired and no request reaches the delegated route.
    """

    native_search.SEARCH.configure(
        configured,
        session_factory=lambda reads: CoreReadSession(
            HomeAssistantRestClient(configured),
            HomeAssistantWebSocketClient(configured),
            core_runtime,
            reads,
        ),
    )
    requirements = tuple(
        sorted(set(static_tool_requirements(native_search.NAME, arguments)))
    )
    authority = core_runtime.acquire(requirements)
    if authority is None:
        raise RuntimeError("native_search_core_lease_unavailable")
    commits = None

    def authorize_core_dispatch() -> bool:
        nonlocal commits
        if commits is not None:
            return core_runtime.revalidate(authority, commits)
        commits = core_runtime.consume(authority)
        return commits is not None

    telemetry, context = begin_request()
    telemetry.caller_id = "real-ha-native-search-caller"
    telemetry.core_dispatch_authorizer = authorize_core_dispatch
    try:
        return await native_search.registered_tool().run(arguments)
    finally:
        # The lease closes with the request.
        telemetry.core_dispatch_authorizer = lambda: False
        if commits is not None:
            core_runtime.finish(commits)
        else:
            core_runtime.release(authority)
        end_request(context)


async def _run_core_2026_9_child_contract(
    websocket: HomeAssistantWebSocketClient,
    token: str,
) -> None:
    """Prove reviewed child-device reads on exact disposable Core releases."""

    binding = _core_binding(EXPECTED_HA_VERSION)
    _assert_device_contract(
        binding is not None,
        "child_device_registry",
    )
    _assert_device_contract(
        UPSTREAM_VERSION == binding.child_consumer, "child_consumer_catalog"
    )
    devices = await websocket.command({"type": "config/device_registry/list"})
    entities = await websocket.command({"type": "config/entity_registry/list"})
    _assert_device_contract(isinstance(devices, list), "child_device_registry")
    _assert_device_contract(isinstance(entities, list), "child_entity")
    devices_by_id = {
        item["id"]: item
        for item in devices
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    switch_entities_by_device: dict[str, list[str]] = {}
    for item in entities:
        if not isinstance(item, dict):
            continue
        device_id = item.get("device_id")
        entity_id = item.get("entity_id")
        if (
            isinstance(device_id, str)
            and isinstance(entity_id, str)
            and entity_id.startswith("switch.")
        ):
            switch_entities_by_device.setdefault(device_id, []).append(entity_id)
    candidates = sorted(
        (
            str(item["parent_device_id"]),
            str(item["id"]),
            sorted(switch_entities_by_device[str(item["id"])])[0],
        )
        for item in devices
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and isinstance(item.get("parent_device_id"), str)
        and item["parent_device_id"] in devices_by_id
        and switch_entities_by_device.get(item["id"])
    )
    _assert_device_contract(bool(candidates), "child_device_registry")
    parent_id, child_id, child_entity_id = candidates[0]
    original_parent_area = devices_by_id[parent_id].get("area_id")
    created_area_id: str | None = None
    registry_directory = None
    core_runtime = None
    body_error: BaseException | None = None
    restore_error: BaseException | None = None
    try:
        area_name = "RC2 Disposable Core Contract"
        area = await websocket.command(
            {
                "type": "config/area_registry/create",
                "name": area_name,
            }
        )
        _assert_device_contract(isinstance(area, dict), "child_effective_area")
        created_area_id = area.get("area_id")
        _assert_device_contract(
            isinstance(created_area_id, str) and bool(created_area_id),
            "child_effective_area",
        )
        await websocket.command(
            {
                "type": "config/device_registry/update",
                "device_id": parent_id,
                "area_id": created_area_id,
            }
        )
        # A fresh disposable Core has no stored Lovelace configuration.  Seed
        # one bounded storage-mode dashboard before Core authority is observed
        # so the dashboard-read capability is verified rather than withheld
        # for absent fixture evidence.
        await websocket.command(
            {
                "type": "lovelace/config/save",
                "config": {
                    "title": "RC2 Disposable Dashboard",
                    "views": [
                        {
                            "title": "Contract",
                            "path": "rc2-contract",
                            "cards": [],
                        }
                    ],
                },
            }
        )
        configured = settings(token)
        core_runtime = CoreRuntime()
        if _core_test_authority(EXPECTED_HA_VERSION):
            # CI-only ephemeral authority exercises data admission without
            # adding test releases to the production compiled release table.
            sys.path.insert(0, str(ROOT / "scripts"))
            from core_registry_contract_lane import configure_with_test_authority
            registry_directory = tempfile.TemporaryDirectory(prefix="core-data-contract-")
            await configure_with_test_authority(
                core_runtime, configured,
                cache_path=Path(registry_directory.name) / "core.json",
                expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""),
                core_version=EXPECTED_HA_VERSION,
            )
        else:
            core_runtime.configure(configured)
            await core_runtime.reconcile_once("startup")
        from core_release_evidence import context as evidence_context
        if evidence_context(EXPECTED_HA_VERSION) is not None:
            from core_evidence_lanes import run_specialized
            await run_specialized(configured, core_runtime)
        else:
            if _alarmo_slot_required(EXPECTED_HA_VERSION):
                alarmo_receipt = _environment_path("REAL_HA_ALARMO_FIXTURE_RECEIPT")
                if alarmo_receipt is None:
                    raise RuntimeError("Required Alarmo disposable fixture missing")
                from alarmo_inspection_contract_acceptance import run_disposable
                alarmo_result = await run_disposable(configured, core_runtime, fixture_receipt=alarmo_receipt,
                    expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""), core_version=EXPECTED_HA_VERSION)
                if alarmo_result.get("result") != "PASS":
                    raise RuntimeError("Required Alarmo disposable scenario did not pass")
                from automation_baseline_contract_acceptance import run_disposable as run_baseline
                baseline_result = await run_baseline(configured,
                    expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""), core_version=EXPECTED_HA_VERSION)
                if baseline_result.get("result") != "PASS":
                    raise RuntimeError("Required baseline disposable scenario did not pass")
                # HAMCP-179: dormant entity-registry metadata contract on the same slot.
                from entity_metadata_contract_acceptance import load_receipt, run_disposable as run_entity_metadata
                entity_metadata_result = await run_entity_metadata(configured,
                    expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""), core_version=EXPECTED_HA_VERSION)
                if entity_metadata_result.get("result") != "PASS":
                    raise RuntimeError("Required entity metadata disposable scenario did not pass")
                # HAMCP-165/069B/155: the seq-13 lanes are defined here and run only when the
                # batch evidence run sets REAL_HA_SEQ13_LANES=enabled; otherwise nothing runs.
                seq13_results = {}
                if os.environ.get("REAL_HA_SEQ13_LANES") == "enabled":
                    import seq13_contract_acceptance as seq13
                    for lane_key in seq13.LANES:
                        seq13_results["seq13_" + lane_key] = await seq13.run_disposable(
                            lane_key, configured, expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""),
                            core_version=EXPECTED_HA_VERSION)
                        if seq13_results["seq13_" + lane_key].get("result") != "PASS":
                            raise RuntimeError("Required seq-13 disposable scenario did not pass")
                    import configuration_delete_contract_acceptance as configuration_delete
                    seq13_results["seq13_configuration_delete"] = await configuration_delete.run_disposable(
                        configured, expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""),
                        core_version=EXPECTED_HA_VERSION)
                    if seq13_results["seq13_configuration_delete"].get("result") != "PASS":
                        raise RuntimeError("Required seq-13 disposable scenario did not pass")
                # HAMCP-269: the seq-15 lanes cover both exact reviewed releases and run only
                # when the batch evidence run sets REAL_HA_SEQ15_LANES=enabled.
                seq15_results = {}
                if os.environ.get("REAL_HA_SEQ15_LANES") == "enabled":
                    import seq15_contract_acceptance as seq15
                    # Only the target slot runs them; the CI upload then requires every receipt.
                    for lane_key in seq15.LANES if EXPECTED_HA_VERSION in seq15.TARGET_CORES else ():
                        try:
                            result = await seq15.run_disposable(
                                lane_key, configured, expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""),
                                core_version=EXPECTED_HA_VERSION)
                        except Exception as exc:
                            # Continue independent lanes, retaining only closed/sanitized diagnostics.
                            output = Path(os.environ[seq15.LANES[lane_key]["output_env"]])
                            retained_failure = seq15.load_receipt(output.read_bytes()) if output.exists() else {}
                            result = {**retained_failure, "result": "FAIL", "lane": lane_key,
                                      "diagnostic": getattr(exc, "contract_diagnostic", {})}
                            output.write_bytes(seq15.receipt_bytes(result))
                            print("Seq-15 lane failed: " + json.dumps(
                                {key: result[key] for key in ("result", "lane", "diagnostic")}, sort_keys=True))
                        seq15_results["seq15_" + lane_key] = result
                # The existing required artifact carries every clearly named proof.
                receipt = Path(os.environ["REAL_HA_ALARMO_RESULT"])
                # HAMCP-180: the shared strict loader refuses a repeated key before the rewrite.
                retained = load_receipt(receipt.read_bytes())
                retained["automation_baseline"] = baseline_result
                retained["entity_metadata"] = entity_metadata_result
                retained.update(seq13_results)
                retained.update(seq15_results)
                receipt.write_text(json.dumps(retained, sort_keys=True, indent=2) + "\n")
                if any(value.get("result") != "PASS" for value in seq15_results.values()):
                    raise RuntimeError("Required seq-15 disposable scenarios failed; inspect retained receipts")
        if _core_test_authority(EXPECTED_HA_VERSION):
            # HAMCP-697 D1: the reads B12 retires and the five write plans, run as
            # registered tools under the gateway's lease rules. Restart is plan and
            # approve only here: later phases still need this Core, so its governed
            # apply is the harness's last phase (_run_governed_core_restart_contract).
            # The reads line (the condition admission proof) prints before any
            # write, and a failed lane check prints its own label (run_coverage).
            from core_tool_coverage_lane import run_coverage
            await run_coverage(configured, core_runtime)
        # Native interval observations must finish before the independent
        # upstream client starts its background traffic. Unexpected commands
        # still fail the observer; they are not silently attributed away.
        await _start_exact_upstream(token)
        read_gateway = UpstreamReadGateway()
        read_gateway.configure(
            configured,
            release_registry=load_reviewed_upstream_release_registry(),
            core_runtime=core_runtime,
        )
        server = FastMCP("rc2-core-2026-9-disposable")
        await read_gateway.reconcile_until_initialized(server)
        if binding.child_consumer in {"8.5.0", "9.2.0"}:
            await _run_script_dependency_contract(configured, core_runtime, read_gateway)
        if _core_test_authority(EXPECTED_HA_VERSION):
            await _run_typed_fan_contract(configured, core_runtime)
        tools = registered_tools(server)
        device_assessment = assess_device_registry(devices, schema=_expected_device_registry_schema())
        core_assessment = core_runtime.health_snapshot()
        gateway_assessment = read_gateway.health_snapshot()
        withheld_core = [
            {
                "capability_id": item["capability_id"],
                "disposition": item["disposition"],
                "reason_code": item["reason_code"],
            }
            for item in core_assessment["authority_profiles"]
            if not str(item["disposition"]).startswith("admitted")
        ]
        # HAMCP-437: ha-mcp 9.2.0 has 27 exact-matched automatic reads;
        # the retired delegated ha_get_hacs_info (HAMCP-290) is unsupported on
        # 9.2.0 and never matched. HAMCP-501 W6: the internal-only reads are
        # matched but not exposed; Engineering's native tool owns each name.
        # HAMCP-652: the retired delegated reads are matched but never
        # exposed either.  ha_get_hacs_info is never matched and
        # ha_config_get_yaml is the optional reader, not an automatic read,
        # so neither is among the 27.
        # Derived from the reviewed policy of the release under test, not
        # from a literal.  9.2.0: 27 policy read routes - 1 internal-only
        # (ha_search) - 23 retired reads that are policy read routes (9 in
        # 2.16, HAMCP-652; 14 in 2.17, HAMCP-730) = 3 listed.
        # ha_get_hacs_info (unsupported) and ha_config_get_yaml (the optional
        # reader) are retired but are not read routes, so they do not count.
        reviewed_reads = {
            entry.upstream_name
            for entry in load_reviewed_upstream_release_registry()
            .by_version[UPSTREAM_VERSION]
            .policy.tools
            if entry.is_read_route
        }
        _assert_device_contract(
            len(tools)
            == len(reviewed_reads)
            - len(reviewed_reads & INTERNAL_ONLY_DELEGATED_READS)
            - len(reviewed_reads & RETIRED_DELEGATED_READS),
            "child_consumer_catalog",
            missing_key="delegated_tool_count",
            diagnostic={
                "registered_tool_count": len(tools),
                "device_registry_complete": device_assessment.complete,
                "device_registry_reason": device_assessment.reason_code,
                "device_record_count": device_assessment.record_count,
                "child_device_count": device_assessment.child_count,
                "core_compatible_count": core_assessment["compatible_count"],
                "core_withheld_count": core_assessment["withheld_count"],
                "core_withheld": withheld_core,
                "gateway_admission_status": gateway_assessment[
                    "admission_status"
                ],
                "gateway_catalog_status": gateway_assessment[
                    "catalog_comparison_status"
                ],
                "gateway_discovery_failure": gateway_assessment[
                    "last_discovery_failure_category"
                ],
                "gateway_exact_match_count": gateway_assessment[
                    "exact_matched_automatic_read_count"
                ],
                "gateway_core_withheld_count": gateway_assessment[
                    "core_withheld_read_count"
                ],
                "gateway_advertised_tool_count": gateway_assessment[
                    "upstream_advertised_tool_count"
                ],
            },
        )
        _assert_device_contract(
            "ha_get_operation_status" not in tools,
            "child_consumer_catalog",
            missing_key="held_tool_absence",
        )
        _assert_device_contract(
            not INTERNAL_ONLY_DELEGATED_READS & set(tools),
            "child_consumer_catalog",
            missing_key="internal_only_not_listed",
        )
        # HAMCP-652: no retired delegated read is listed, under its own name
        # or under the alias.
        _assert_device_contract(
            not (
                RETIRED_DELEGATED_READS
                | {f"{ALIAS_PREFIX}{name}" for name in RETIRED_DELEGATED_READS}
            )
            & set(tools),
            "child_consumer_catalog",
            missing_key="retired_not_listed",
        )
        # HAMCP-730 (D10, 2.17): ha_get_device, ha_get_entity_exposure and
        # ha_get_overview are retired delegated reads, so they are no longer
        # child consumers.
        calls = {
            "ha_search": {
                "query": child_entity_id,
                "domain_filter": "switch",
                "exact_match": True,
                "result_fields": ["entity_id", "area"],
                "limit": 20,
            },
        }
        results: dict[str, dict[str, Any]] = {}
        for name, arguments in calls.items():
            consumer_scenario = f"child_consumer_{name}"
            if name == native_search.NAME:
                # HAMCP-501 W6: Engineering's native ha_search, which
                # reaches the delegated route only internally.
                encoded = json.loads(
                    await _call_native_search(
                        configured, core_runtime, read_gateway, arguments
                    )
                )
            else:
                tool = tools.get(name)
                _assert_device_contract(
                    tool is not None,
                    consumer_scenario,
                    missing_key="registration",
                )
                assert tool is not None
                encoded = json.loads(await tool.run(arguments))
            _assert_device_contract(
                encoded.get("success") is True,
                consumer_scenario,
                missing_key="engineering_envelope_success",
            )
            metadata = encoded.get("metadata")
            _assert_device_contract(
                isinstance(metadata, dict)
                and metadata.get("fallback") == "none"
                and (
                    metadata.get("provider") == "engineering"
                    and metadata.get("fallback_occurred") is False
                    and metadata.get("subcall_route") == "not_admitted"
                    # HAMCP-537 D-5: a domain-filtered search reads no
                    # configuration body, so it discloses none.
                    and "config_bodies" not in metadata
                    if name == native_search.NAME
                    else metadata.get("provider") == "upstream_read_gateway"
                    and metadata.get("upstream_version") == UPSTREAM_VERSION
                ),
                consumer_scenario,
                missing_key="engineering_metadata",
            )
            data = encoded.get("data")
            _assert_device_contract(
                isinstance(data, dict),
                consumer_scenario,
                missing_key="upstream_data_mapping",
            )
            assert isinstance(data, dict)
            results[name] = data
        projects_child_entity: dict[str, bool] = {}
        for name, result in results.items():
            consumer_scenario = f"child_consumer_{name}"
            _assert_device_contract(
                isinstance(result, dict) and result.get("success") is True,
                consumer_scenario,
                missing_key="upstream_success",
            )
            _assert_device_contract(
                read_gateway.health_snapshot()["fallback_count"] == 0,
                consumer_scenario,
                missing_key="zero_fallback",
            )
            projects_child_entity[name] = _contains_exact_projection(
                result, child_entity_id
            )
        # One assertion over every consumer, so a single run names each one
        # that omits the child entity.  Tool and key names and booleans only.
        child_entity_diagnostic: dict[str, object] = {
            "missing_consumers": [
                name for name, found in projects_child_entity.items() if not found
            ],
            "result_top_level_keys": {
                name: sorted(
                    token
                    for key in result
                    if key not in (child_id, child_entity_id, parent_id)
                    and (
                        token := _bounded_diagnostic_token(
                            key, maximum=64, punctuation="_"
                        )
                    )
                )[:20]
                for name, result in results.items()
            },
            "contains_child_device_id": {
                name: _contains_exact_projection(result, child_id)
                for name, result in results.items()
            },
        }
        if len(json.dumps(child_entity_diagnostic, separators=(",", ":"))) > 2000:
            child_entity_diagnostic.pop("result_top_level_keys")
        _assert_device_contract(
            all(projects_child_entity.values()),
            "child_entity",
            diagnostic=child_entity_diagnostic,
        )
        _assert_device_contract(
            _contains_exact_projection(results["ha_search"], created_area_id)
            or _contains_exact_projection(results["ha_search"], area_name),
            "child_effective_area",
        )
    except BaseException as exc:
        body_error = exc
    finally:
        try:
            await websocket.command(
                {
                    "type": "config/device_registry/update",
                    "device_id": parent_id,
                    "area_id": original_parent_area,
                }
            )
            if created_area_id is not None:
                await websocket.command(
                    {
                        "type": "config/area_registry/delete",
                        "area_id": created_area_id,
                    }
                )
        except BaseException as exc:
            restore_error = exc
        finally:
            # Keep authority persistence available through the final consumer
            # read; then close the test-owned lifecycle socket before cleanup.
            if core_runtime is not None:
                monitor = core_runtime._connection_monitor_task
                core_runtime.request_reconciliation(connection_changed=True)
                if monitor is not None:
                    await asyncio.gather(monitor, return_exceptions=True)
            if registry_directory is not None:
                registry_directory.cleanup()
    if body_error is not None and restore_error is not None:
        raise ExceptionGroup(
            "Core child-device contract and restoration both failed",
            [body_error, restore_error],
        )
    if body_error is not None:
        raise body_error
    if restore_error is not None:
        raise restore_error


async def _run_typed_fan_contract(configured, core_runtime):
    """Only the fixed synthetic entity in this job's disposable Core/container."""
    from datetime import datetime, timezone
    from uuid import uuid4
    from ha_mcp_engineering.fan.service import FanService
    from ha_mcp_engineering.fan.authority import FanCoreAuthority
    from ha_mcp_engineering.fan.contracts import FanRequest, digest
    from ha_mcp_engineering.providers.upstream_fan import FanProvider
    from ha_mcp_engineering.request_context import begin_request, end_request
    with tempfile.TemporaryDirectory(prefix="typed-fan-contract-") as directory:
        service = FanService(directory,
                             FanProvider.configured(configured, HomeAssistantRestClient(configured),
                                                    HomeAssistantWebSocketClient(configured)),
                             FanCoreAuthority(core_runtime))
        telemetry, context = begin_request()
        try:
            for action, percentage in (("turn_on", 50), ("set_percentage", 75), ("turn_off", None)):
                request = FanRequest(
                    entity_id="fan.hamcp_contract_fan", action=action, percentage=percentage,
                    operation_id=f"{int(datetime.now(timezone.utc).timestamp())}-{uuid4().hex}",
                )
                telemetry.ordinary_fan_binding = digest(request.model_dump())
                receipt = await service.control(request)
                for _ in range(6):
                    if receipt["terminal"]:
                        break
                    await asyncio.sleep(2)
                    receipt = await service.reconcile(request.task_id)
                assert receipt["state"] == "succeeded_verified", receipt["state"]
                assert receipt["provider_attempt_count"] == 1
                assert receipt["dispatch_intent_recorded"] is True
                duplicate = await service.control(request)
                assert duplicate == receipt
            readback = await service.adapter.prepare(request)
            assert readback.baseline["state"] == "off"
            assert not service.locks.records()
            assert service.health()["nonterminal_tasks"] == 0
            assert service.health()["fallback_count"] == 0
            print(json.dumps({"typed_fan_contract": "PASS", "operations": 3,
                              "duplicate_mutations": 0, "restored": "off"}))
        finally:
            telemetry.ordinary_fan_binding = None
            await service.close()
            end_request(context)


async def _cleanup_configuration_resources(
    gateway: ConfigurationResourceGateway,
) -> None:
    """Delete only fixed disposable fixtures and prove their absence."""

    for resource_type in reversed(RESOURCE_ORDER):
        resource_id = RESOURCE_IDS[resource_type]
        if await gateway.read(resource_type, resource_id) is None:
            continue
        if resource_type in {"input_boolean", "input_number"}:
            object_id = resource_id.split(".", 1)[1]
            await gateway.websocket_client.command(
                {
                    "type": f"{resource_type}/delete",
                    f"{resource_type}_id": object_id,
                }
            )
        else:
            # Literal per-type templates; the generic shape is unregistered.
            if resource_type == "automation":
                route = rest_path("/config/automation/config/{}", resource_id)
            elif resource_type == "script":
                route = rest_path("/config/script/config/{}", resource_id)
            else:
                raise AssertionError(f"Unexpected REST cleanup type: {resource_type}")
            await gateway.rest_client.request("DELETE", route)
        assert await gateway.read(resource_type, resource_id) is None


async def _run_governed_core_restart_contract(token: str) -> None:
    """HAMCP-732: one governed Core restart, applied and verified.

    It takes the disposable Core away, so it runs after every other phase and
    after the fixture cleanup, on its own Core runtime.
    """

    from core_registry_contract_lane import configure_with_test_authority
    from core_tool_coverage_lane import run_restart_apply

    configured = settings(token)
    core_runtime = CoreRuntime()
    with tempfile.TemporaryDirectory(prefix="core-restart-authority-") as directory:
        try:
            await configure_with_test_authority(
                core_runtime, configured, cache_path=Path(directory) / "core.json",
                expected_image=os.environ.get("HA_CONTRACT_IMAGE", ""),
                core_version=EXPECTED_HA_VERSION)
            await run_restart_apply(configured, core_runtime)
        finally:
            monitor = core_runtime._connection_monitor_task
            core_runtime.request_reconciliation(connection_changed=True)
            if monitor is not None:
                await asyncio.gather(monitor, return_exceptions=True)


async def run_contracts() -> None:
    phase = "bootstrap"
    gateway = None
    failure = None
    cleanup_attempted = False
    cleanup_succeeded: bool | None = None
    cleanup_failure: BaseException | None = None
    try:
        token = (
            _load_prepared_token()
            if TOKEN_PATH is not None
            else await bootstrap_disposable_admin()
        )
        configured = settings(token)
        rest = HomeAssistantRestClient(configured)
        websocket = HomeAssistantWebSocketClient(configured)
        gateway = ConfigurationResourceGateway(rest, websocket)
        legacy_automation_gateway = AutomationGateway(rest)
        phase = "runtime_readiness"
        await wait_for_runtime_ready(rest)

        phase = "http_configuration_migration"
        await _assert_http_configuration_contract()

        phase = _device_contract_phase(EXPECTED_HA_VERSION)
        if phase == CHILD_CONTRACT_PHASE:
            await _run_core_2026_9_child_contract(websocket, token)
        else:
            await _run_device_migration_contract(rest, websocket, token)

        phase = "fresh_resource_preflight"
        for resource_type in RESOURCE_ORDER:
            assert (
                await gateway.read(
                    resource_type, RESOURCE_IDS[resource_type]
                )
                is None
            )

        phase = "governed_configuration_plan"
        await _run_governed_configuration_contract(gateway, token)

        phase = "governed_helper_state"
        await _run_governed_helper_state_contract(
            gateway, rest, websocket, token
        )

        phase = "legacy_automation_compatibility"
        await _run_legacy_automation_compatibility_contract(
            legacy_automation_gateway
        )

        phase = "f2_policy_acceptance"
        await _run_f2_policy_acceptance_contract(gateway, token)

        phase = "direct_resource_updates"
        await _run_direct_update_contract(gateway)

        phase = "strict_configuration_validation"
        _assert_strict_configuration_check(await gateway.validate_all())

        phase = "rest_and_websocket_inventory"
        runtime_config = await rest.request("GET", rest_path("/config"))
        assert isinstance(runtime_config, dict)
        assert runtime_config.get("version") == EXPECTED_HA_VERSION
        states = await rest.request("GET", rest_path("/states"))
        assert isinstance(states, list)
        websocket_states = await websocket.command({"type": "get_states"})
        entity_registry = await websocket.command({"type": "config/entity_registry/list"})
        area_registry = await websocket.command({"type": "config/area_registry/list"})
        services = await websocket.command({"type": "get_services"})
        system_log = await websocket.command({"type": "system_log/list"})
        assert isinstance(entity_registry, list)
        assert isinstance(area_registry, list)
        assert isinstance(websocket_states, list)
        assert isinstance(services, dict)
        assert isinstance(system_log, list)
        assert services
        assert all(
            isinstance(item, dict) and "entity_id" in item and "state" in item
            for item in states
        )
        assert all(
            isinstance(item, dict) and "entity_id" in item and "state" in item
            for item in websocket_states
        )
        assert all(
            isinstance(item, dict) and "area_id" in item and "name" in item
            for item in area_registry
        )
        assert all(
            isinstance(item, dict) and "entity_id" in item and "platform" in item
            for item in entity_registry
        )
        assert all(
            isinstance(item, dict)
            and {"name", "message", "level", "timestamp"}.issubset(item)
            for item in system_log
        )

        # The trace contract is required, not silently skipped. Reloading and
        # firing this isolated event occur only in the disposable container.
        phase = "trace_generation"
        await harness_request(rest.settings, "POST", "/services/automation/reload", {})
        await harness_request(
            rest.settings,
            "POST",
            "/events/dev14_real_contract_trigger",
            {"source": "disposable_contract"},
        )
        normalized = None
        for _ in range(30):
            await asyncio.sleep(1)
            normalized = await fetch_normalized_trace_list(
                websocket.command,
                RESOURCE_IDS["automation"],
                known_secrets=(token,),
            )
            if normalized.headers:
                break
        assert normalized is not None and normalized.headers
        trace = normalized.headers[0]
        run_id = trace.run_id
        assert run_id
        assert trace.started_at
        detail = await websocket.command(
            {
                "type": "trace/get",
                "domain": "automation",
                "item_id": RESOURCE_IDS["automation"],
                "run_id": run_id,
            }
        )
        assert isinstance(detail, dict)
        assert isinstance(detail.get("trace"), dict)
        assert isinstance(detail.get("config"), dict)
    except Exception as exc:
        failure = exc
    finally:
        try:
            await _remove_exact_upstream()
        except Exception as upstream_cleanup_error:
            if failure is None:
                phase = "exact_upstream_cleanup"
                failure = upstream_cleanup_error
        if gateway is not None:
            cleanup_attempted = True
            try:
                await _cleanup_configuration_resources(gateway)
                cleanup_succeeded = True
            except Exception as cleanup_error:
                cleanup_succeeded = False
                cleanup_failure = cleanup_error
                if failure is None:
                    phase = "configuration_fixture_cleanup"
                    failure = cleanup_error
    if failure is None and _core_test_authority(EXPECTED_HA_VERSION):
        # Last: nothing may use the disposable Core after its restart.
        phase = "governed_core_restart"
        try:
            await _run_governed_core_restart_contract(token)
        except Exception as exc:
            failure = exc
    if failure is not None:
        _attach_cleanup_evidence(
            failure,
            attempted=cleanup_attempted,
            succeeded=cleanup_succeeded,
            failure=cleanup_failure,
        )
        setattr(failure, "contract_phase", phase)
        raise failure


def _parse_args(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run disposable Home Assistant compatibility contracts."
    )
    parser.add_argument(
        "--prepare-migration-fixture",
        action="store_true",
        help="Persist the fixture through exact Home Assistant 2026.7.2.",
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    parsed = _parse_args([] if arguments is None else arguments)
    try:
        if parsed.prepare_migration_fixture:
            asyncio.run(prepare_migration_fixture())
        else:
            asyncio.run(run_contracts())
    except Exception as exc:
        # Client exceptions and these selected fields are intentionally safe;
        # never print response bodies, paths, tokens, or onboarding values.
        details = getattr(exc, "details", {})
        safe_details = {
            key: details.get(key)
            for key in ("status", "method", "endpoint_category")
            if details.get(key) is not None
        }
        error_code = getattr(getattr(exc, "code", None), "value", None)
        scenario = getattr(exc, "contract_scenario", "unknown")
        if scenario not in {
            "setup",
            "standard_admin",
            "elevated_admin",
            "prohibited",
            *_DEVICE_CONTRACT_SCENARIOS,
        }:
            scenario = "unknown"
        missing_key = getattr(exc, "contract_missing_key", None)
        if (
            not isinstance(missing_key, str)
            or not (0 < len(missing_key) <= 64)
            or any(
                not (character.isalnum() or character in "_-")
                for character in missing_key
            )
        ):
            missing_key = None
        diagnostic = getattr(exc, "contract_diagnostic", None)
        diagnostic_json = (
            json.dumps(
                diagnostic,
                sort_keys=True,
                separators=(",", ":"),
            )
            if isinstance(diagnostic, dict)
            else "null"
        )
        print(
            "Real Home Assistant contract failure: "
            f"phase={getattr(exc, 'contract_phase', 'unknown')} "
            f"scenario={scenario} "
            f"type={type(exc).__name__} code={error_code or 'unclassified'} "
            f"missing_key={missing_key or 'none'} details={safe_details} "
            f"diagnostic={diagnostic_json}",
            file=sys.stderr,
        )
        return 1
    if parsed.prepare_migration_fixture:
        print("Exact Home Assistant 2026.7.2 migration fixture prepared.")
    else:
        print(
            f"Real Home Assistant {EXPECTED_HA_VERSION} contract assertions passed."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
