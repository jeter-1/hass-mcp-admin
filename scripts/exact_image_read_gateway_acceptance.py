"""Exact-image acceptance: Engineering serves its own tools and never uses ha-mcp.

This script is intentionally transport-level.  CI starts the reviewed ha-mcp
image, the current Engineering image, and the synthetic read-only HA fixture
before invoking it.

HAMCP-897 (release 2.21.0): ha-mcp is no longer a provider. The reviewed image
stays in the lane, still configured, only to show that Engineering does not
contact it: the peer's own request log is counted around the whole Engineering
inspection, and every read ha-mcp once served is refused as an unknown tool.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import sys
import tempfile
import traceback
from types import MappingProxyType
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import exact_image_admission_91_runners as runners  # noqa: E402
from harness_send import harness_url  # noqa: E402

from ha_mcp_engineering.tools import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_COUNT,
    get_registered_server,
    registered_tools,
)
from ha_mcp_engineering.tools.search import (  # noqa: E402
    ANNOTATIONS as NATIVE_SEARCH_ANNOTATIONS,
    NATIVE_SEARCH_SCHEMA_FINGERPRINT,
)
from ha_mcp_engineering.clients.websocket import (  # noqa: E402
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.clients.upstream_read import (  # noqa: E402
    McpReadGatewayTransport,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import (  # noqa: E402
    PlanStatus,
)
from ha_mcp_engineering.governance.operational import (  # noqa: E402
    BackupAdministrationGateway,
)
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleGateway,
    UPSTREAM_PROVIDER_CONTRACT_FIELDS,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
)
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    ExecutionTaskState,
)
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalProvider,
)
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleProviderError,
    ReviewedOperationalLifecycleProvider,
)
from ha_mcp_engineering.providers.supervisor_self import (  # noqa: E402
    SupervisorSelfAddonIdentity,
)
from ha_mcp_engineering.providers import (  # noqa: E402
    upstream_reads_9_1,
    upstream_reads_9_2,
    upstream_yaml_reader,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    catalog_fingerprint,
    load_reviewed_upstream_release_registry,
    runtime_annotation_fingerprint,
    read_annotation_fingerprint,
    runtime_description_fingerprint,
    schema_fingerprint,
)
from ha_mcp_engineering.skill_library import (  # noqa: E402
    SKILL_ENTRY,
    SKILL_NAME,
    shipped as shipped_skill_library,
)
from ha_mcp_engineering.tools import skill_guide as native_skill_guide  # noqa: E402
from ha_mcp_engineering.version import SERVER_VERSION  # noqa: E402
from ha_mcp_engineering.request_context import current_request_id  # noqa: E402


EXPECTED_ENGINEERING_BASELINE_COUNT = ENGINEERING_STATIC_TOOL_COUNT
# HAMCP-319: the Engineering expectation is bound to the image under test,
# selected by the image's self-reported get_server_health server.version. Only
# the current source's expectation (SERVER_VERSION) is reviewed; any other
# version fails closed. HAMCP-437 (release 2.9.0) retired the 2.4.2-beta.6 and
# 2.4.2-beta.7 expectations with the in-place rollback stage they served
# (HAMCP-405).


def reported_engineering_version(health: dict[str, Any]) -> Any:
    data = health.get("data") if isinstance(health.get("data"), dict) else health
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    return server.get("version")


def require_reviewed_engineering_version(health: dict[str, Any]) -> None:
    """The image under test must report exactly the current source's version."""

    reported_version = reported_engineering_version(health)
    if isinstance(reported_version, str) and reported_version == SERVER_VERSION:
        return
    raise AcceptanceFailure(
        "The Engineering image reported an unreviewed Engineering version.",
        diagnostics={
            "observed_engineering_version": (
                reported_version[:64]
                if isinstance(reported_version, str)
                else type(reported_version).__name__
            ),
            "reviewed_engineering_versions": [SERVER_VERSION],
        },
    )


def former_delegated_names(
    policy: Any,
    optional_on_wire: frozenset[str],
    base_names: frozenset[str] | set[str],
) -> tuple[str, ...]:
    """The names ha-mcp's reads were, or would have been, listed under.

    Every reviewed read route, and every optional tool the peer has on the wire.
    A name an Engineering-native tool owns was listed under the ``ha_mcp__``
    alias; the plain name is the native tool and stays callable.
    """

    names = {entry.exposed_name for entry in policy.tools if entry.is_read_route}
    return tuple(
        sorted(
            f"{ALIAS_PREFIX}{name}" if name in base_names else name
            for name in names | optional_on_wire
        )
    )


def require_retired_health(health: dict[str, Any], phase: str) -> None:
    """Health must be readable and say ``retired``, nothing else, for ha-mcp."""

    require_equal(
        runners.health_problem(health) or runners.retired_health_problem(health),
        None,
        f"Engineering health does not say that ha-mcp is retired ({phase})",
    )


def native_skill_guide_problem(
    value: dict[str, Any], *, skill: str, file: str, library: Any
) -> str | None:
    """Why a plain-name ``ha_get_skill_guide`` reply is not the native serving.

    ``None`` when the reply is Engineering-native, dispatched nothing to an
    upstream and carries exactly the bytes the pinned manifest lists.
    """

    if value.get("success") is not True:
        return "native skill guide did not succeed"
    metadata = value.get("metadata") or {}
    if metadata.get("provider") != "engineering":
        return "native skill guide provider is not engineering"
    if metadata.get("fallback") != "none" or metadata.get("fallback_occurred") is not False:
        return "native skill guide reported a fallback"
    if metadata.get("upstream_calls") != 0:
        return "native skill guide reported an upstream call"
    shipped_skill = library.skill(skill)
    entry = shipped_skill.file(file) if shipped_skill else None
    if entry is None:
        return "pinned manifest does not list the skill file"
    contents = find_values(value, "content")
    digests = find_values(value, "sha256")
    if len(contents) != 1 or not isinstance(contents[0], str):
        return "native skill guide returned no single content value"
    served = contents[0].encode("utf-8")
    if hashlib.sha256(served).hexdigest() != entry.sha256:
        return "served bytes differ from the pinned manifest digest"
    if served != entry.text.encode("utf-8"):
        return "served bytes differ from the pinned manifest text"
    if digests != [entry.sha256]:
        return "served digest differs from the pinned manifest"
    return None


# Releases whose exact evidence carries the app-tool transition (no
# ha_get_addon). Their operational dispositions come from each registry row:
# backup is held on all of them; lifecycle is held except where the row admits
# it. HAMCP-371: the reviewed capture ha-mcp-9.2.0.json lists ha_get_app and
# ha_manage_app and no ha_get_addon. HAMCP-401 Phase 1: 9.2.0 admits lifecycle
# over those tools; its backup stays held.
APP_TOOL_TRANSITION_VERSIONS = frozenset(
    {"8.4.1", "8.4.3", "8.5.0", "8.6.0", "9.1.0", "9.1.2", "9.2.0"}
)
# HAMCP-401: the reviewed entry and exact upstream tools each admitted
# lifecycle probe must bind on a transition release. A release whose row
# admits lifecycle without an entry here fails acceptance.
ADMITTED_LIFECYCLE_PROBE_EXPECTATIONS = MappingProxyType(
    {
        "9.2.0": MappingProxyType(
            {
                "entry_id": "ha-mcp-v9.2.0-9de5bf6c",
                "tools": MappingProxyType(
                    {
                        # HAMCP-644: reload, Home Assistant restart and
                        # backup no longer dispatch through ha-mcp; only the
                        # add-on restart keeps an upstream tool contract.
                        "restart_addon": ("ha_get_app", "ha_manage_app"),
                    }
                ),
            }
        ),
    }
)
# The name prefix a delegated ha-mcp read used to carry beside a native tool.
ALIAS_PREFIX = "ha_mcp__"
ACCEPTANCE_TIMEOUT_SECONDS = 120
MAX_DIAGNOSTIC_ITEMS = 32
MAX_FAILURE_MESSAGE_CHARS = 512
EXPECTED_STOCK_COUNTS_BY_VERSION = {
    "7.14.1": {
        "automatic_read": 26,
        "mixed_or_requires_wrapper": 14,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "7.14.2": {
        "automatic_read": 26,
        "mixed_or_requires_wrapper": 14,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.0.0": {
        "automatic_read": 24,
        "held_for_canary": 2,
        "mixed_or_requires_wrapper": 14,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.1.0": {
        "automatic_read": 24,
        "held_for_canary": 2,
        "mixed_or_requires_wrapper": 13,
        "persistent_write": 33,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.1.1": {
        "automatic_read": 25,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 13,
        "persistent_write": 33,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.2.0": {
        "automatic_read": 25,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 13,
        "persistent_write": 33,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.4.1": {
        "automatic_read": 25,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 13,
        "persistent_write": 33,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.4.3": {
        "automatic_read": 28,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 10,
        "persistent_write": 33,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    "8.6.0": {
        "automatic_read": 28, "held_for_canary": 1,
        "mixed_or_requires_wrapper": 10, "persistent_write": 32,
        "physical_or_high_risk_action": 4, "prohibited": 1, "unsupported": 1,
    },
    "8.5.0": {
        "automatic_read": 28,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 10,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 1,
    },
    # HAMCP-319: the reviewed 9.1.0 policy reclassifies ha_get_hacs_info from
    # automatic_read to unsupported; every other count equals 8.5.0.
    "9.1.0": {
        "automatic_read": 27,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 10,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 2,
    },
    # HAMCP-351: the reviewed 9.1.2 policy keeps every 9.1.0 disposition.
    "9.1.2": {
        "automatic_read": 27,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 10,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 2,
    },
    # HAMCP-371: classification_counts of the reviewed 9.2.0 registry policy
    # (upstream_tool_policy_9_2_0.json, loaded through the release registry).
    "9.2.0": {
        "automatic_read": 27,
        "held_for_canary": 1,
        "mixed_or_requires_wrapper": 10,
        "persistent_write": 32,
        "physical_or_high_risk_action": 4,
        "prohibited": 1,
        "unsupported": 2,
    },
}


class _HeldDispositionRecordingTransport(McpReadGatewayTransport):
    """Record the exact local authority refusal before MCP session teardown."""

    validator_invoked: bool = False
    validator_refusal_category: str | None = None
    validator_refusal_dispatched: bool | None = None

    async def execute_read(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        catalog_validator: Any,
        **kwargs: Any,
    ):
        def record_refusal(catalog: Any) -> None:
            self.validator_invoked = True
            try:
                catalog_validator(catalog)
            except OperationalLifecycleProviderError as exc:
                self.validator_refusal_category = exc.category
                self.validator_refusal_dispatched = exc.dispatched
                raise

        return await super().execute_read(
            tool_name,
            arguments,
            catalog_validator=record_refusal,
            **kwargs,
        )


async def held_operational_provider_acceptance(
    release: Any,
    *,
    endpoint: str,
    fixture_stats_url: str,
    settings: Settings,
) -> dict[str, Any]:
    """Exercise the lifecycle provider as its registry row disposes it.

    A held provider must refuse before any tool call. Where the row admits
    lifecycle (HAMCP-401 Phase 1: 9.2.0), the lifecycle probe must instead
    bind the reviewed contracts of the real image, again with no dispatch.

    HAMCP-644: the held-backup lane is removed. Backup create no longer goes
    through ha-mcp for any release, so there is no ha-mcp backup disposition
    to hold; ``inspect_operational_backup`` proves the native backup path.
    """

    disposition = release.provider_disposition("lifecycle")
    require(
        disposition in {"held", "admitted"},
        "unreviewed operational provider authority was not held",
    )
    lifecycle_held = disposition == "held"
    before = fixture_stats(fixture_stats_url)
    if lifecycle_held:
        lifecycle_transport = _HeldDispositionRecordingTransport(
            endpoint,
            timeout_seconds=30.0,
            client_version=SERVER_VERSION,
        )
        lifecycle = ReviewedOperationalLifecycleProvider()
        lifecycle.configure(
            settings,
            transport=lifecycle_transport,
        )
        lifecycle_dispatch_prepared = False

        async def prepare_lifecycle_dispatch() -> None:
            nonlocal lifecycle_dispatch_prepared
            lifecycle_dispatch_prepared = True

        try:
            await lifecycle.restart_addon(
                "abcdef12_ha_mcp",
                before_dispatch=prepare_lifecycle_dispatch,
            )
        except OperationalLifecycleProviderError as exc:
            require(
                exc.dispatched is False,
                "held lifecycle provider did not fail before dispatch",
            )
        else:
            raise AcceptanceFailure("held lifecycle provider became actionable")
        lifecycle_health = lifecycle.health_snapshot()
        require(
            lifecycle_transport.validator_invoked
            and lifecycle_transport.validator_refusal_category
            == "provider_held"
            and lifecycle_transport.validator_refusal_dispatched is False,
            "lifecycle provider did not enforce the held release disposition",
        )
        require(
            (lifecycle_health.get("request_counts") or {}).get(
                "restart_addon"
            )
            == 1
            and sum(
                (lifecycle_health.get("dispatch_counts") or {}).values()
            )
            == 0
            and lifecycle_health.get("fallback_count") == 0
            and lifecycle_dispatch_prepared is False,
            "held lifecycle provider accounting changed",
        )
        lifecycle_result = {
            "status": "quarantined",
            "provider_disposition": disposition,
            "provider_attempt_count": 1,
            "provider_dispatch_count": sum(
                (lifecycle_health.get("dispatch_counts") or {}).values()
            ),
            "fallback_count": lifecycle_health.get("fallback_count"),
        }
    else:
        lifecycle_result = await admitted_lifecycle_probe_acceptance(
            release,
            endpoint=endpoint,
            settings=settings,
        )
    after = fixture_stats(fixture_stats_url)
    require(
        before.get("rest_reads") == after.get("rest_reads")
        and before.get("websocket_reads")
        == after.get("websocket_reads")
        and before.get("http_mutations")
        == after.get("http_mutations")
        and before.get("websocket_mutations")
        == after.get("websocket_mutations"),
        "held operational provider reached Home Assistant",
    )
    return lifecycle_result


async def admitted_lifecycle_probe_acceptance(
    release: Any,
    *,
    endpoint: str,
    settings: Settings,
) -> dict[str, Any]:
    """Probe each admitted lifecycle operation against the real image.

    The probe only lists tools. Each operation must bind the reviewed entry
    and the reviewed runtime contract fingerprint of each exact upstream
    tool, with no request and no dispatch. The caller proves the fixture
    counters are unchanged.
    """

    expectation = ADMITTED_LIFECYCLE_PROBE_EXPECTATIONS.get(release.version)
    require(
        expectation is not None
        and release.entry_id == expectation["entry_id"],
        "admitted lifecycle release has no reviewed probe expectation",
    )
    lifecycle = ReviewedOperationalLifecycleProvider()
    lifecycle.configure(
        settings,
        transport=McpReadGatewayTransport(
            endpoint,
            timeout_seconds=30.0,
            client_version=SERVER_VERSION,
        ),
    )
    operations: dict[str, Any] = {}
    for operation, tools in expectation["tools"].items():
        try:
            evidence = (await lifecycle.probe(operation)).as_dict()
        except OperationalLifecycleProviderError as exc:
            raise AcceptanceFailure(
                f"admitted lifecycle probe {operation} failed: "
                f"{exc.category}"
            ) from None
        bound = {
            tool: release.tool_contracts_by_name[
                tool
            ].runtime_contract_fingerprint
            for tool in tools
        }
        require(
            evidence.get("compatibility_entry_id")
            == expectation["entry_id"]
            and evidence.get("server_version") == release.version
            and evidence.get("tool_contract_fingerprints") == bound
            and evidence.get("fallback_occurred") is False,
            f"admitted lifecycle probe {operation} did not bind the "
            "reviewed tool contracts",
        )
        operations[operation] = {
            "compatibility_entry_id": evidence["compatibility_entry_id"],
            "tool_contract_fingerprints": dict(bound),
            "argument_constraints": evidence.get("argument_constraints"),
        }
    health = lifecycle.health_snapshot()
    require(
        health.get("probe_counts")
        == {operation: 1 for operation in expectation["tools"]}
        and not health.get("request_counts")
        and sum((health.get("dispatch_counts") or {}).values()) == 0
        and health.get("fallback_count") == 0
        and health.get("selected_compatibility_entry_id")
        == expectation["entry_id"],
        "admitted lifecycle probe accounting changed",
    )
    return {
        "status": "admitted",
        "provider_disposition": "admitted",
        "probe_only": True,
        "compatibility_entry_id": expectation["entry_id"],
        "operations": operations,
        "provider_attempt_count": 0,
        "provider_dispatch_count": 0,
        "fallback_count": health.get("fallback_count"),
    }


UPSTREAM_ADDON_INVENTORY_ARGUMENTS = {
    "source": "installed",
    "include_stats": False,
}
UPSTREAM_ERROR_CALLS = {
    "missing_operation": {
        "tool": "ha_get_operation_status",
        "reviewed_versions": ("7.14.1", "7.14.2"),
        "arguments": {
            "operation_id": ["synthetic-missing-operation"],
            "timeout_seconds": 0,
        },
        "upstream_code": "RESOURCE_NOT_FOUND",
        "public_code": "resource_not_found",
        "failure_category": "resource_not_found",
        "retryable": False,
        "fixture_counter": None,
    },
    "provider_failure": {
        "tool": "ha_get_state",
        "arguments": {
            "entity_id": "sensor.issue_57_synthetic_provider_failure"
        },
        "upstream_code": "SERVICE_CALL_FAILED",
        "public_code": "provider_error",
        "failure_category": "upstream_error",
        "retryable": True,
        "fixture_counter": (
            "rest_reads",
            "/api/states/{entity_id}",
        ),
    },
    "validation": {
        "tool": "ha_search",
        "shape_name": "invalid_search",
        "arguments": {"search_types": []},
        "upstream_code": "VALIDATION_FAILED",
        "public_code": "invalid_request",
        "failure_category": "invalid_request",
        "retryable": False,
        "fixture_counter": None,
    },
    "missing_entity": {
        "tool": "ha_get_state",
        "shape_name": "missing_state",
        "arguments": {"entity_id": "sensor.issue_57_missing_entity"},
        "upstream_code": "ENTITY_NOT_FOUND",
        "public_code": "entity_not_found",
        "failure_category": "entity_not_found",
        "retryable": False,
        "fixture_counter": (
            "rest_reads",
            "/api/states/{entity_id}",
        ),
    },
    "missing_automation": {
        "tool": "ha_config_get_automation",
        "shape_name": "missing_automation",
        "arguments": {"identifier": "issue_57_missing_automation"},
        "upstream_code": "RESOURCE_NOT_FOUND",
        "public_code": "automation_not_found",
        "failure_category": "automation_not_found",
        "retryable": False,
        "fixture_counter": (
            "rest_reads",
            "/api/config/automation/config/{id}",
        ),
    },
    "missing_registry_entity": {
        "tool": "ha_get_entity",
        "shape_name": "missing_registry_entity",
        "arguments": {
            "entity_id": (
                "sensor.compatibility_review_missing_registry_entity"
            )
        },
        "upstream_code": "SERVICE_CALL_FAILED",
        "public_code": "entity_not_found",
        "failure_category": "entity_not_found",
        "retryable": False,
        "fixture_counter": (
            "websocket_reads",
            "config/entity_registry/get",
        ),
    },
}
EXPECTED_ERROR_SHAPE_FINGERPRINTS = {
    "invalid_search": {
        # HAMCP-319: reviewed capture ha-mcp-9.1.0.json error_shapes.
        "9.1.0": "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939",
        # HAMCP-351: reviewed capture ha-mcp-9.1.2.json error_shapes.
        "9.1.2": "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939",
        # HAMCP-371: reviewed capture ha-mcp-9.2.0.json error_shapes.
        "9.2.0": "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939",
        "8.6.0": "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939",
        "8.5.0": "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939",
        "legacy": (
            "63e37a2f037ff46e9908c41745aca0e368c0cb6811a28104c990113055abdfee"
        ),
        "8.4.1": (
            "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939"
        ),
        "8.4.3": (
            "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939"
        ),
    },
    "missing_state": {
        "legacy": (
            "8a705d923e27b7f0bd5675c49b972697874db226303b0ad8e159b83793f1950c"
        ),
    },
    "missing_automation": {
        "legacy": (
            "965faf0ef1864aad32d79da308763a92f024cf2d70cde40344832e76dbe85ba5"
        ),
    },
    "missing_registry_entity": {
        "legacy": (
            "3e1148ad27428880af39facca3605d530996850931d3e55c5d908f69ecc2d9c8"
        ),
    },
}
MAX_OBSERVED_CHARS = 600
MAX_OBSERVED_ITEMS = 24
MAX_OBSERVED_STRING_CHARS = 96
# A failure keeps strings this long until an output sink redacts and then cuts
# them, so a secret is replaced whole before any cut can leave its prefix.
MAX_HELD_STRING_CHARS = 4096


def redact_secrets(text: str, secrets: tuple[str, ...]) -> str:
    """Replace every secret, longest first, so a long one is not left as a stub."""

    for secret in sorted({item for item in secrets if item}, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    return text


def _bounded_value(
    value: Any,
    *,
    depth: int = 0,
    secrets: tuple[str, ...] = (),
    max_string: int = MAX_OBSERVED_STRING_CHARS,
) -> Any:
    """A bounded, secret-free rendering of an observed or expected value.

    Only names, counts, booleans and short strings the script itself derives are
    passed here; anything else is reduced to its type name. Secrets are replaced
    in each string before it is cut to ``max_string``.
    """

    def text(item: str) -> str:
        return redact_secrets(item, secrets)[:max_string]

    def nested(item: Any) -> Any:
        return _bounded_value(
            item, depth=depth + 1, secrets=secrets, max_string=max_string
        )

    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return text(value)
    if isinstance(value, (set, frozenset)):
        return sorted(nested(item) for item in value)[:MAX_OBSERVED_ITEMS]
    if isinstance(value, (list, tuple)):
        return [nested(item) for item in value[:MAX_OBSERVED_ITEMS]]
    if isinstance(value, dict) and depth < 2:
        return {
            text(str(key)): nested(item)
            for key, item in sorted(value.items(), key=lambda row: str(row[0]))[
                :MAX_OBSERVED_ITEMS
            ]
        }
    return type(value).__name__


class AcceptanceFailure(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        diagnostics: dict[str, Any] | None = None,
        observed: Any = None,
        expected: Any = None,
    ) -> None:
        super().__init__(message[:MAX_HELD_STRING_CHARS])
        self.diagnostics = diagnostics or {}
        self.observed = _bounded_value(observed, max_string=MAX_HELD_STRING_CHARS)
        self.expected = _bounded_value(expected, max_string=MAX_HELD_STRING_CHARS)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AcceptanceFailure(message)


def require_equal(observed: Any, expected: Any, message: str) -> None:
    """``require(observed == expected)`` that reports both sides on failure."""

    if observed != expected:
        raise AcceptanceFailure(message, observed=observed, expected=expected)


def require_absent(observed: Any, message: str) -> None:
    """Require an empty collection; the failure names what was present."""

    if observed:
        raise AcceptanceFailure(message, observed=observed, expected=[])


def failure_location(exc: BaseException) -> str | None:
    """``file:line`` of the innermost frame in this script, or ``None``."""

    here = Path(__file__).name
    location = None
    for frame in traceback.extract_tb(exc.__traceback__):
        if Path(frame.filename).name == here:
            location = f"{here}:{frame.lineno}"
    return location


def endpoint_secrets(*endpoints: str) -> tuple[str, ...]:
    """Every endpoint and each of its path segments, longest first.

    The access secret rides in an endpoint's path, so none of these may print.
    """

    values: set[str] = set()
    for endpoint in endpoints:
        values.add(endpoint)
        values.update(
            segment
            for segment in urlsplit(endpoint).path.split("/")
            if len(segment) >= 8
        )
    return tuple(sorted(values, key=len, reverse=True))


def failure_line(
    exc: BaseException,
    *,
    secrets: tuple[str, ...] = (),
) -> str:
    """One bounded line naming the failing check, safe for a public job log."""

    leaves = _exception_leaves(exc)
    acceptance = next(
        (item for item in leaves if isinstance(item, AcceptanceFailure)), None
    )
    leaf = acceptance if acceptance is not None else (leaves[0] if leaves else exc)
    parts = [f"acceptance check failed at {failure_location(leaf) or 'unknown'}"]
    if acceptance is not None:
        parts.append(redact_secrets(str(acceptance), secrets)[:MAX_FAILURE_MESSAGE_CHARS])
        if acceptance.observed is not None or acceptance.expected is not None:
            for label, value in (
                ("observed", acceptance.observed),
                ("expected", acceptance.expected),
            ):
                rendered = json.dumps(
                    _bounded_value(value, secrets=secrets),
                    sort_keys=True,
                    default=str,
                )
                parts.append(f"{label}={rendered[:MAX_OBSERVED_CHARS]}")
    else:
        parts.append(
            "execution failure: "
            + ",".join(sorted({type(item).__name__[:64] for item in leaves})[:8])
        )
    line = redact_secrets(" | ".join(parts), secrets)
    return line[: MAX_FAILURE_MESSAGE_CHARS + 2 * MAX_OBSERVED_CHARS]


def upstream_wire_arguments(
    version: str, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Direct-upstream arguments for one exact release.

    Engineering keeps the shipped 8.5 public schema for 9.1.0, 9.1.2 and 9.2.0
    and rebuilds the exact wire arguments through the compiled adapter
    (HAMCP-319 section 7; HAMCP-351; HAMCP-371). A direct upstream probe of
    those releases sends those same wire arguments; every other release takes
    the public arguments unchanged.
    """

    if version in upstream_reads_9_2.RELEASES:
        adapter = upstream_reads_9_2
    elif version in upstream_reads_9_1.RELEASES:
        adapter = upstream_reads_9_1
    else:
        return dict(arguments)
    release = load_reviewed_upstream_release_registry().by_version[version]
    return adapter.read_arguments(release.policy.by_name[tool], arguments)


def verify_850_gateway_fixture_capture(captured: dict, reviewed: dict) -> None:
    """Require the exact capture, accounting only for the owned fixture's one ID.

    Upstream 311d6dc tools_config_automations.py:_raise_automation_not_found
    includes available_automation_ids. The reviewed real-Core registry had no
    automations; this gateway fixture contains automation.gateway_fixture.
    Keep both observations intact and reject every other contract difference.
    """
    require(reviewed.get("server_version") == "8.5.0", "fixture reference version changed")
    expected = json.loads(json.dumps(reviewed))
    error = expected["error_shapes"]["missing_automation"]
    require(error == {
        "is_error": True,
        "structured_code": "RESOURCE_NOT_FOUND",
        "shape_fingerprint": "8053f5169c2558019d1a5adab930c1ed65855ff20cf3e677863ddfbe224c3aa3",
    }, "reviewed empty-registry error contract changed")
    error["shape_fingerprint"] = EXPECTED_ERROR_SHAPE_FINGERPRINTS["missing_automation"]["legacy"]
    require(captured == expected, "exact gateway fixture capture changed")


def _exception_leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        values: list[BaseException] = []
        for nested in exc.exceptions[:MAX_DIAGNOSTIC_ITEMS]:
            values.extend(_exception_leaves(nested))
            if len(values) >= MAX_DIAGNOSTIC_ITEMS:
                break
        return values[:MAX_DIAGNOSTIC_ITEMS]
    return [exc]


def _bounded_failure_result(
    exc: BaseException, *, secrets: tuple[str, ...] = ()
) -> dict[str, Any]:
    leaves = _exception_leaves(exc)
    acceptance = next(
        (item for item in leaves if isinstance(item, AcceptanceFailure)),
        None,
    )
    governance = next(
        (item for item in leaves if isinstance(item, GovernanceError)),
        None,
    )
    failure = {
        "category": (
            "acceptance_failure"
            if acceptance is not None
            else "acceptance_execution_failure"
        ),
        "message": (
            redact_secrets(str(acceptance), secrets)[:MAX_FAILURE_MESSAGE_CHARS]
            if acceptance is not None
            else "The bounded exact-image acceptance did not complete."
        ),
        "exception_types": sorted(
            {type(item).__name__[:128] for item in leaves}
        )[:MAX_DIAGNOSTIC_ITEMS],
    }
    if governance is not None:
        failure["error_code"] = governance.code.value
    location = failure_location(acceptance or (leaves[0] if leaves else exc))
    if location is not None:
        failure["check_location"] = location
    if acceptance is not None and (
        acceptance.observed is not None or acceptance.expected is not None
    ):
        failure["observed"] = _bounded_value(acceptance.observed, secrets=secrets)
        failure["expected"] = _bounded_value(acceptance.expected, secrets=secrets)
    return {
        "result": "FAIL",
        "failure": failure,
        "diagnostics": (
            acceptance.diagnostics
            if isinstance(acceptance, AcceptanceFailure)
            else {}
        ),
    }


async def _grant_authority_v3_bundle(
    service: ChangeGovernanceService,
    plan_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Grant every server-required action through the production authority."""

    plan_id = str(plan_snapshot["plan_id"])
    plan_hash = str(plan_snapshot["plan_hash"])
    pending = service.approve(plan_id, plan_hash)
    for _ in range(2):
        _review, csrf = await service.issue_external_csrf(
            plan_id, pending["challenge_id"]
        )
        result = await service.decide_external_approval(
            plan_id=plan_id,
            challenge_id=pending["challenge_id"],
            expected_plan_hash=plan_hash,
            approval_kind="apply",
            approval_action=pending["approval_action"],
            csrf_nonce=csrf,
            decision="approve",
            approver_principal=(
                "home_assistant_admin_ingress:"
                "synthetic-exact-image-acceptance-admin"
            ),
        )
        if result.get("status") == "approved":
            return result
        require(
            result.get("status") == "approval_pending",
            "authority-v3 approval did not advance deterministically",
        )
        pending = result
    raise AcceptanceFailure(
        "authority-v3 approval did not reach a terminal grant"
    )


async def _seed_dispatched_lifecycle_recovery(
    service: ChangeGovernanceService,
    plan_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Seed one crash-recovery boundary without invoking the provider."""

    require(
        plan_snapshot.get("policy_decision", {}).get("policy_class")
        == "elevated_admin",
        "lifecycle recovery fixture was not elevated",
    )
    require(
        plan_snapshot.get("policy_decision", {}).get(
            "required_acknowledgements"
        )
        == ["plan_approval", "elevated_risk_acknowledgement"],
        "lifecycle recovery fixture omitted required acknowledgements",
    )
    await _grant_authority_v3_bundle(service, plan_snapshot)
    plan_id = str(plan_snapshot["plan_id"])
    plan_hash = str(plan_snapshot["plan_hash"])
    plan = service.repository.get(plan_id)
    require(
        plan is not None and plan.operational is not None,
        "approved lifecycle plan was not persisted",
    )
    assert plan is not None and plan.operational is not None
    task, reused = service._resolve_task_for_apply(plan, plan_hash)
    require(
        task is not None and reused is False,
        "lifecycle recovery fixture did not reserve one durable task",
    )
    assert task is not None
    service._record_task_event(
        task,
        "preflight_started",
        new_state=ExecutionTaskState.PREFLIGHT,
        changes={"started_at": service._timestamp()},
    )
    service._active_task_ids_by_plan[plan.plan_id] = task.task_id
    try:
        service._consume_approval_bundle(plan)
        attempted_at = service._timestamp()
        plan.status = PlanStatus.APPLYING
        plan.execution_outcome = "dispatching"
        plan.apply_request_id = current_request_id()
        plan.operational.dispatch.update(
            {
                "attempt_count": 1,
                "dispatched": True,
                "request_id": plan.apply_request_id,
                "attempted_at": attempted_at,
                "provider_response_received": True,
                "provider_response_at": attempted_at,
                "provider_result": {"result": "accepted"},
            }
        )
        service._record(
            plan,
            f"{plan.operation.value}_dispatch_recorded",
            "success",
        )
        service._record(
            plan,
            f"{plan.operation.value}_provider_completed",
            "success",
        )
        plan.status = PlanStatus.VERIFICATION_REQUIRED
        plan.execution_outcome = "verification_pending"
        plan.operational.final_outcome = "verification_pending"
        plan.operational.verification.status = "verification_pending"
        service.repository.save(plan)
    finally:
        service._active_task_ids_by_plan.pop(plan.plan_id, None)

    persisted = service.repository.get(plan.plan_id)
    reserved = service.task_repository.get_for_plan(plan.plan_id)
    require(
        persisted is not None
        and reserved is not None
        and reserved.task_id == task.task_id,
        "lifecycle recovery authority was not durably materialized",
    )
    assert persisted is not None and reserved is not None
    service._require_policy_snapshot(persisted)
    event_types = [event.event_type for event in reserved.events]
    require(
        {
            "task_created",
            "approval_consumed",
            "dispatch_attempted",
        }.issubset(event_types),
        "lifecycle recovery task omitted transaction events",
    )
    require(
        event_types.index("task_created")
        < event_types.index("approval_consumed")
        < event_types.index("dispatch_attempted"),
        "lifecycle recovery task ordering was not durable",
    )
    require(
        reserved.approval_reference.get("authority_version") == 3
        and reserved.approval_reference.get("approval_bundle_state")
        == "consumed"
        and reserved.approval_reference.get("same_principal_confirmed")
        is True
        and len(reserved.provider_attempts) == 1,
        "lifecycle recovery task omitted authority-v3 evidence",
    )
    return {
        "plan_id": plan.plan_id,
        "task_id": reserved.task_id,
        "plan_hash": plan_hash,
        "policy_decision_hash": (
            persisted.policy_decision.policy_decision_hash
            if persisted.policy_decision is not None
            else None
        ),
    }


def _bounded_catalog_diagnostics(
    health: dict[str, Any],
    *,
    expected_names: set[str],
    observed_names: set[str],
    readiness: dict[str, Any],
) -> dict[str, Any]:
    data = health.get("data") if isinstance(health.get("data"), dict) else {}
    # Only the status word: a block that is not retired may hold anything.
    statuses = {
        name: (
            str(data[name].get("status"))[:64]
            if isinstance(data.get(name), dict)
            else None
        )
        for name in runners.RETIRED_HEALTH_BLOCKS
    }
    return {
        "initial_catalog_readiness": readiness,
        "missing_expected_tools": sorted(expected_names - observed_names)[
            :MAX_DIAGNOSTIC_ITEMS
        ],
        "unexpected_tools": sorted(observed_names - expected_names)[
            :MAX_DIAGNOSTIC_ITEMS
        ],
        "ha_mcp_health_status": statuses,
    }


def engineering_readiness(endpoint: str) -> dict[str, Any]:
    parts = urlsplit(endpoint)
    ready_url = urlunsplit((parts.scheme, parts.netloc, "/ready", "", ""))
    try:
        with urlopen(harness_url(ready_url), timeout=5) as response:  # noqa: S310 - fixed CI endpoint
            status = response.status
            raw = response.read(1024)
    except HTTPError as exc:
        status = exc.code
        raw = exc.read(1024)
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        value = {}
    return {
        "http_status": status,
        "ready": value.get("ready") is True,
        "initial_reconciliation_required": (
            value.get("initial_reconciliation_required") is True
        ),
        "initial_reconciliation_complete": (
            value.get("initial_reconciliation_complete") is True
        ),
        "status": (
            value.get("status")[:64]
            if isinstance(value.get("status"), str)
            else "unknown"
        ),
    }


async def list_all_tools(session: ClientSession) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        result = await session.list_tools(cursor)
        values.extend(
            tool.model_dump(mode="json", by_alias=True, exclude_none=True)
            for tool in result.tools
        )
        cursor = result.nextCursor
        if not cursor:
            return values
        require(cursor not in seen, "catalog cursor repeated")
        seen.add(cursor)


def decode_tool_result(
    result: Any,
    *,
    context: str = "unspecified_tool_result",
) -> dict[str, Any]:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and "result" not in structured:
        return structured
    content_diagnostics: list[dict[str, Any]] = []
    for item in getattr(result, "content", []):
        text = getattr(item, "text", None)
        item_diagnostics = {
            "content_type": type(item).__name__[:64],
            "has_text": isinstance(text, str),
        }
        if isinstance(text, str):
            item_diagnostics.update(
                {
                    "text_byte_count": len(text.encode("utf-8")),
                    "truncated_response_marker": "[truncated at " in text[-128:],
                }
            )
        content_diagnostics.append(item_diagnostics)
        if isinstance(text, str):
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                records: list[dict[str, Any]] = []
                for line in text.splitlines():
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        records = []
                        break
                    if not isinstance(record, dict):
                        records = []
                        break
                    records.append(record)
                if records:
                    return {"records": records}
                continue
            if isinstance(value, dict):
                return value
    raise AcceptanceFailure(
        "tool result did not contain a bounded JSON object",
        diagnostics={
            "result_context": context[:128],
            "is_error": getattr(result, "isError", None) is True,
            "structured_content_type": type(structured).__name__[:64],
            "structured_result_present": (
                isinstance(structured, dict) and "result" in structured
            ),
            "content": content_diagnostics[:8],
        },
    )


def _shape_projection(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(name): _shape_projection(item)
            for name, item in sorted(value.items())
        }
    if isinstance(value, list):
        return [_shape_projection(item) for item in value[:32]]
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "unsupported"


def decode_upstream_error_evidence(result: Any) -> dict[str, str]:
    require(
        getattr(result, "isError", False) is True,
        "pinned upstream error call did not set isError=true",
    )
    content = getattr(result, "content", [])
    require(
        isinstance(content, list) and len(content) == 1,
        "pinned upstream error call returned an ambiguous content envelope",
    )
    text = getattr(content[0], "text", None)
    require(
        isinstance(text, str) and len(text.encode("utf-8")) <= 16_384,
        "pinned upstream error text was missing or oversized",
    )
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, RecursionError, UnicodeError) as exc:
        raise AcceptanceFailure(
            "pinned upstream error text was not JSON"
        ) from exc
    require(
        isinstance(value, dict)
        and value.get("success") is False
        and isinstance(value.get("error"), dict)
        and isinstance(value["error"].get("code"), str),
        "pinned upstream error envelope shape changed",
    )
    return {
        "structured_code": value["error"]["code"],
        "shape_fingerprint": schema_fingerprint(
            _shape_projection(value)
        ),
    }


def find_values(value: Any, key: str) -> list[Any]:
    found: list[Any] = []
    if isinstance(value, dict):
        for name, item in value.items():
            if name == key:
                found.append(item)
            found.extend(find_values(item, key))
    elif isinstance(value, list):
        for item in value:
            found.extend(find_values(item, key))
    return found


def find_dicts(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        found.append(value)
        for item in value.values():
            found.extend(find_dicts(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(find_dicts(item))
    return found


# HAMCP-501 W6: the delegated ha_search calls this harness made, now made
# to Engineering's native ha_search (the listing, the fixture-induced
# partial and the search_types [] validation refusal). HAMCP-537: the
# Engineering container here has no configuration mount, so the
# automation search's partial is the files source failing as a whole
# (``body_source_failed``) and the ``config_bodies`` disclosure is absent.
NATIVE_SEARCH_LISTING_ARGUMENTS = MappingProxyType(
    {"domain_filter": "sun", "limit": 5}
)
NATIVE_SEARCH_PARTIAL_ARGUMENTS = MappingProxyType(
    {"query": "gateway_fixture", "search_types": ("automation",), "limit": 5}
)
NATIVE_SEARCH_REFUSAL_ARGUMENTS = MappingProxyType({"search_types": ()})
ROUTING_FALLBACK_METRICS = (
    "fallback_attempts",
    "fallback_successes",
    "prohibited_fallback_attempts",
)
ROUTING_PROVIDER_METRICS = (
    "requests_by_provider",
    "successful_requests_by_provider",
    "failures_by_provider",
)


def _call_arguments(arguments: MappingProxyType) -> dict[str, Any]:
    return {
        key: list(value) if isinstance(value, tuple) else value
        for key, value in arguments.items()
    }


def _routing_counters(health: dict[str, Any]) -> dict[str, Any]:
    routing = next(
        (
            item
            for item in find_values(health, "provider_routing")
            if isinstance(item, dict)
        ),
        {},
    )
    require(bool(routing), "provider-routing metrics missing from Engineering health")
    return routing


def _provider_delta(
    before: dict[str, Any], after: dict[str, Any], metric: str
) -> dict[str, int]:
    old = before.get(metric) if isinstance(before.get(metric), dict) else {}
    new = after.get(metric) if isinstance(after.get(metric), dict) else {}
    require(isinstance(after.get(metric), dict), f"provider-routing metric missing: {metric}")
    return {
        str(name)[:64]: int(new.get(name, 0)) - int(old.get(name, 0))
        for name in sorted(set(old) | set(new))
        if int(new.get(name, 0)) != int(old.get(name, 0))
    }


def _partial_reason_codes(data: dict[str, Any]) -> list[list[Any]]:
    reasons = data.get("partial_reasons")
    if not isinstance(reasons, list):
        return []
    return [
        [
            str(item.get("reason"))[:64],
            str(item.get("search_type"))[:64],
            str(item.get("code"))[:64],
        ]
        for item in reasons[:32]
        if isinstance(item, dict)
    ]


async def inspect_native_search(
    session: ClientSession,
    fixture_stats_url: str,
) -> dict[str, Any]:
    """Engineering's native ha_search, checked in its own health bracket.

    The equivalents of the delegated ha_search checks: the listing
    succeeds; the fixture-induced partial keeps the usable automation
    and reports partial; ``search_types: []`` is refused before any
    read; the audit keeps each outcome; and no fallback occurs.
    """

    health_before = decode_tool_result(
        await session.call_tool("get_server_health", {}),
        context="engineering_health_before_native_search",
    )
    routing_before = _routing_counters(health_before)
    calls: dict[str, dict[str, Any]] = {}
    replies: dict[str, dict[str, Any]] = {}
    for label, arguments in (
        ("listing", NATIVE_SEARCH_LISTING_ARGUMENTS),
        ("partial", NATIVE_SEARCH_PARTIAL_ARGUMENTS),
    ):
        value = decode_tool_result(
            await session.call_tool("ha_search", _call_arguments(arguments)),
            context=f"native_search:{label}",
        )
        metadata = value.get("metadata") or {}
        data = value.get("data") or {}
        require(value.get("success") is True, f"native ha_search {label} failed")
        require(
            metadata.get("provider") == "engineering",
            f"native ha_search {label} provider mismatch",
        )
        require(
            metadata.get("fallback") == "none"
            and metadata.get("fallback_occurred") is False,
            f"native ha_search {label} fallback mismatch",
        )
        require(
            # HAMCP-643: flow-helper rows are native; no sub-call route is
            # admitted (the key stays until tools/search.py drops it).
            metadata.get("subcall_route") == "not_admitted",
            f"native ha_search {label} sub-call route mismatch",
        )
        require(
            isinstance(data.get("partial"), bool),
            f"native ha_search {label} did not return an exact partial boolean",
        )
        require(
            metadata.get("completeness")
            == ("partial" if data["partial"] else "complete"),
            f"native ha_search {label} completeness mismatch",
        )
        # HAMCP-537 D-5: the disclosure is metadata only, never a warning
        # or a partial reason, and absent when no body was read.
        require(
            "config_bodies" not in metadata,
            f"native ha_search {label} disclosed bodies it did not read",
        )
        require(
            "files_as_saved" not in json.dumps(metadata.get("warning_codes"))
            and "files_as_saved" not in json.dumps(data.get("partial_reasons")),
            f"native ha_search {label} reported the body disclosure as a warning",
        )
        replies[label] = data
        calls[label] = {
            "tool": "ha_search",
            "request_id": value.get("request_id"),
            "provider": metadata.get("provider"),
            "completeness": metadata.get("completeness"),
            "subcall_route": metadata.get("subcall_route"),
            "config_bodies": metadata.get("config_bodies"),
            "partial_reasons": _partial_reason_codes(data),
        }
    listing_entities = replies["listing"].get("entities")
    require(
        isinstance(listing_entities, list)
        and any(
            isinstance(item, dict) and item.get("entity_id") == "sun.sun"
            for item in listing_entities
        ),
        "native ha_search listing lost the fixture's sun.sun entity",
    )
    partial_data = replies["partial"]
    require(partial_data.get("partial") is True, "fixture did not induce partial native ha_search")
    require(
        ["not_searched", "automation", "body_source_failed"]
        in _partial_reason_codes(partial_data),
        "partial native ha_search did not report the unmounted configuration files",
    )
    partial_automations = partial_data.get("automations")
    require(
        isinstance(partial_automations, list)
        and any(
            isinstance(item, dict)
            and item.get("entity_id") == "automation.gateway_fixture"
            for item in partial_automations
        ),
        "partial native ha_search did not retain the known usable automation evidence",
    )

    # The refusal: before the Core lease and any read, so neither the HA
    # fixture nor any provider counter moves.
    health_before_refusal = decode_tool_result(
        await session.call_tool("get_server_health", {}),
        context="engineering_health_before_native_search_refusal",
    )
    stats_before_refusal = fixture_stats(fixture_stats_url)
    refused = decode_tool_result(
        await session.call_tool(
            "ha_search", _call_arguments(NATIVE_SEARCH_REFUSAL_ARGUMENTS)
        ),
        context="native_search:refusal",
    )
    require(
        fixture_stats(fixture_stats_url) == stats_before_refusal,
        "native ha_search refusal reached Home Assistant",
    )
    require(refused.get("success") is False, "native ha_search search_types [] succeeded")
    require(
        refused.get("error_code") == "validation_failure",
        "native ha_search search_types [] classification mismatch",
    )
    refused_details = refused.get("details") or {}
    require(
        refused_details.get("reason") == "empty_search_types"
        and refused_details.get("parameter") == "search_types",
        "native ha_search search_types [] refusal reason mismatch",
    )
    refused_metadata = refused.get("metadata") or {}
    require(
        refused_metadata.get("provider") == "none"
        and refused_metadata.get("fallback") == "none"
        and refused_metadata.get("fallback_occurred") is False,
        "native ha_search refusal provider or fallback mismatch",
    )
    calls["refusal"] = {
        "tool": "ha_search",
        "request_id": refused.get("request_id"),
        "public_error_code": refused.get("error_code"),
        "reason": refused_details.get("reason"),
    }
    health_after = decode_tool_result(
        await session.call_tool("get_server_health", {}),
        context="engineering_health_after_native_search",
    )
    routing_after = _routing_counters(health_after)
    routing_before_refusal = _routing_counters(health_before_refusal)
    for metric in ROUTING_PROVIDER_METRICS:
        require(
            not _provider_delta(routing_before_refusal, routing_after, metric),
            f"native ha_search refusal moved a provider counter: {metric}",
        )

    audit = decode_tool_result(
        await session.call_tool(
            "get_audit_log",
            {"event": "tool_call", "lines": 200},
        ),
        context="engineering_audit_after_native_search",
    )
    records = find_dicts(audit)
    for label, expected_status, expected_error in (
        ("listing", "success", None),
        ("partial", "partial", None),
        ("refusal", "failure", "validation_failure"),
    ):
        request_id = calls[label]["request_id"]
        require(bool(request_id), f"native ha_search {label} omitted its request ID")
        require(
            any(
                record.get("request_id") == request_id
                and record.get("tool_name") == "ha_search"
                and record.get("result_status") == expected_status
                and record.get("error_code") == expected_error
                and (record.get("parameters") or {}).get("provider")
                == "engineering"
                for record in records
            ),
            f"audit did not preserve the native ha_search {label} outcome",
        )
    native_ids = {calls[label]["request_id"] for label in calls}
    native_text = json.dumps(
        [record for record in records if record.get("request_id") in native_ids],
        sort_keys=True,
    )
    for unsafe_value in ("gateway_fixture", "VALIDATION_FAILED"):
        require(
            unsafe_value not in native_text,
            "audit copied native ha_search query or upstream error text",
        )

    for metric in ROUTING_FALLBACK_METRICS:
        require(
            routing_after.get(metric) == routing_before.get(metric),
            f"native ha_search moved a fallback metric: {metric}",
        )
    for metric in ROUTING_PROVIDER_METRICS:
        require(
            not _provider_delta(routing_before, routing_after, metric).get(
                "upstream_read_gateway"
            ),
            f"native ha_search moved a read-gateway counter: {metric}",
        )
    return {
        "calls": calls,
        "provider_routing_deltas": {
            metric: _provider_delta(routing_before, routing_after, metric)
            for metric in ROUTING_PROVIDER_METRICS
        },
        "partial_results_delta": int(routing_after.get("partial_results", 0))
        - int(routing_before.get("partial_results", 0)),
    }


def fixture_stats(url: str) -> dict[str, Any]:
    with urlopen(harness_url(url), timeout=5) as response:  # noqa: S310 - fixed CI fixture URL
        return json.load(response)


async def inspect_upstream(
    endpoint: str,
    *,
    expected_upstream_version: str,
) -> tuple[list[dict[str, Any]], str, dict[str, dict[str, Any]]]:
    error_envelopes: dict[str, dict[str, Any]] = {}
    async with streamablehttp_client(harness_url(endpoint)) as (read, write, _session_id):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            require(initialized.serverInfo.name == "ha-mcp", "upstream name mismatch")
            require(
                initialized.serverInfo.version == expected_upstream_version,
                "upstream version mismatch",
            )
            tools = await list_all_tools(session)
            tool_names = {item.get("name") for item in tools}
            if expected_upstream_version in APP_TOOL_TRANSITION_VERSIONS:
                require(
                    "ha_get_addon" not in tool_names
                    and {"ha_get_app", "ha_manage_app"} <= tool_names,
                    "reviewed app-tool transition did not match exact evidence",
                )
            else:
                addon_inventory = decode_tool_result(
                    await session.call_tool(
                        "ha_get_addon",
                        UPSTREAM_ADDON_INVENTORY_ARGUMENTS,
                    )
                )
                require(
                    addon_inventory.get("success") is True,
                    "pinned upstream rejected exact add-on inventory arguments",
                )
                addons = addon_inventory.get("addons")
                require(
                    isinstance(addons, list)
                    and any(
                        isinstance(addon, dict)
                        and addon.get("slug") == "abcdef12_ha_mcp"
                        and addon.get("version")
                        == expected_upstream_version
                        for addon in addons
                    ),
                    "pinned upstream add-on inventory identity was incomplete",
                )
            for name, expected in UPSTREAM_ERROR_CALLS.items():
                reviewed_versions = expected.get("reviewed_versions")
                if (
                    reviewed_versions is not None
                    and expected_upstream_version not in reviewed_versions
                ):
                    continue
                result = await session.call_tool(
                    expected["tool"],
                    upstream_wire_arguments(
                        expected_upstream_version,
                        expected["tool"],
                        expected["arguments"],
                    ),
                )
                evidence = decode_upstream_error_evidence(result)
                code = evidence["structured_code"]
                require(
                    code == expected["upstream_code"],
                    f"pinned upstream {name} error code changed",
                )
                shape_name = expected.get("shape_name")
                if isinstance(shape_name, str):
                    expected_shapes = EXPECTED_ERROR_SHAPE_FINGERPRINTS[
                        shape_name
                    ]
                    expected_shape = expected_shapes.get(
                        expected_upstream_version,
                        expected_shapes.get("legacy"),
                    )
                    require(
                        evidence["shape_fingerprint"] == expected_shape,
                        f"pinned upstream {name} error shape changed",
                    )
                error_envelopes[name] = {
                    "tool": expected["tool"],
                    "is_error": True,
                    "upstream_code": code,
                    "shape_fingerprint": evidence[
                        "shape_fingerprint"
                    ],
                }
    return tools, catalog_fingerprint(tools), error_envelopes


ANNOTATION_KEYS = (
    "readOnlyHint",
    "destructiveHint",
    "idempotentHint",
    "openWorldHint",
)


async def inspect_native_skill_guide(
    session: ClientSession,
    advertised_by_name: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """HAMCP-640: Engineering serves the pinned shipped skill library itself."""

    name = native_skill_guide.NAME
    annotations = advertised_by_name[name].get("annotations") or {}
    require(
        all(
            annotations.get(key) == getattr(native_skill_guide.ANNOTATIONS, key)
            for key in ANNOTATION_KEYS
        ),
        "native ha_get_skill_guide annotation mismatch",
    )
    value = decode_tool_result(
        await session.call_tool(name, {"skill": SKILL_NAME, "file": SKILL_ENTRY}),
        context=f"native_read:{name}",
    )
    problem = native_skill_guide_problem(
        value, skill=SKILL_NAME, file=SKILL_ENTRY, library=shipped_skill_library()
    )
    require(problem is None, problem or "")
    return {
        "tool": name,
        "request_id": value.get("request_id"),
        "provider": (value.get("metadata") or {}).get("provider"),
        "alias": None,
    }


async def inspect_engineering(
    endpoint: str,
    fixture_stats_url: str,
    *,
    policy: Any,
    optional_on_wire: frozenset[str] = frozenset(),
    peer_requests: Callable[[], int],
) -> dict[str, Any]:
    """Engineering alone, with the peer up, configured and never contacted.

    ``peer_requests`` counts the POST lines in the peer's own request log. The
    harness contacted the peer before this function runs, so the first count
    must be above zero: a log that cannot be read is not silence.
    """

    peer_request_control = peer_requests()
    require(
        type(peer_request_control) is int and peer_request_control > 0,
        "the peer request log does not show the harness's own requests",
    )
    readiness = engineering_readiness(endpoint)
    if readiness["http_status"] != 200 or readiness["ready"] is not True:
        raise AcceptanceFailure(
            "Engineering did not publish a ready initial catalog.",
            diagnostics={"initial_catalog_readiness": readiness},
        )
    base_names = {
        tool.name for tool in registered_tools(get_registered_server()).values()
    }
    require(
        len(base_names) == EXPECTED_ENGINEERING_BASELINE_COUNT,
        (
            "local Engineering baseline is not "
            f"{EXPECTED_ENGINEERING_BASELINE_COUNT} tools"
        ),
    )
    async with streamablehttp_client(harness_url(endpoint)) as (read, write, _session_id):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            require(
                initialized.serverInfo.name == "ha-engineering-beta",
                "Engineering server name mismatch",
            )
            advertised = await list_all_tools(session)
            advertised_by_name = {item["name"]: item for item in advertised}
            names = set(advertised_by_name)
            if "get_server_health" not in names:
                raise AcceptanceFailure(
                    "The bounded Engineering health tool is missing.",
                    diagnostics={
                        "initial_catalog_readiness": readiness,
                        "missing_expected_tools": ["get_server_health"],
                        "observed_tool_count": len(names),
                    },
                )
            health_before = decode_tool_result(
                await session.call_tool("get_server_health", {}),
                context="engineering_health_before_calls",
            )
            # HAMCP-319: bind the expectation to the Engineering image under test.
            require_reviewed_engineering_version(health_before)
            require_retired_health(health_before, "before the calls")
            routing_before = _routing_counters(health_before)
            fallback_before = find_values(health_before, "fallback_count")

            require("ha_get_logs" not in names, "raw log delegation is reachable")
            require("ha_call_service" not in names, "write-classified tool is advertised")
            if names != base_names or len(advertised) != len(names):
                raise AcceptanceFailure(
                    "The Engineering catalog is not exactly its own static tools.",
                    diagnostics=_bounded_catalog_diagnostics(
                        health_before,
                        expected_names=base_names,
                        observed_names=names,
                        readiness=readiness,
                    ),
                )
            # HAMCP-501 W6: the native tool's own schema and annotations.
            native_search_tool = advertised_by_name["ha_search"]
            require(
                schema_fingerprint(native_search_tool.get("inputSchema") or {})
                == NATIVE_SEARCH_SCHEMA_FINGERPRINT,
                "native ha_search schema mismatch",
            )
            native_annotations = native_search_tool.get("annotations") or {}
            require(
                all(
                    native_annotations.get(key)
                    == getattr(NATIVE_SEARCH_ANNOTATIONS, key)
                    for key in ANNOTATION_KEYS
                ),
                "native ha_search annotation mismatch",
            )

            # HAMCP-897: every read ha-mcp once served is gone, and asking for
            # one reaches neither Home Assistant nor the peer.
            refused_names = former_delegated_names(policy, optional_on_wire, base_names)
            require(bool(refused_names), "no former delegated read to ask for")
            stats_before_refusals = fixture_stats(fixture_stats_url)
            still_served = [
                name
                for name in (*refused_names, "ha_call_service")
                if not runners.refused_undispatched(
                    await session.call_tool(name, {}), name
                )
            ]
            require_absent(still_served, "a former ha-mcp tool is still callable")
            require(
                fixture_stats(fixture_stats_url) == stats_before_refusals,
                "a refused former ha-mcp tool reached Home Assistant",
            )

            native_served = {
                native_skill_guide.NAME: await inspect_native_skill_guide(
                    session, advertised_by_name
                )
            }
            native_search = await inspect_native_search(session, fixture_stats_url)

            audit_text = json.dumps(
                decode_tool_result(
                    await session.call_tool(
                        "get_audit_log", {"event": "tool_call", "lines": 200}
                    ),
                    context="engineering_audit_after_calls",
                ),
                sort_keys=True,
            )
            require(
                native_served[native_skill_guide.NAME]["request_id"] in audit_text,
                "audit missing the native skill guide request",
            )
            require(
                runners.SYNTHETIC_HA_TOKEN not in audit_text,
                "audit reflected the Home Assistant token",
            )

            health_after = decode_tool_result(
                await session.call_tool("get_server_health", {}),
                context="engineering_health_after_calls",
            )
            require_retired_health(health_after, "after the calls")
            routing_after = _routing_counters(health_after)
            fallback_after = find_values(health_after, "fallback_count")

    for metric in ROUTING_PROVIDER_METRICS:
        for phase, routing in (("before", routing_before), ("after", routing_after)):
            require(
                isinstance(routing.get(metric), dict),
                f"provider-routing metric missing {phase} the calls: {metric}",
            )
            require_equal(
                routing[metric].get("upstream_read_gateway", 0),
                0,
                f"the read gateway counted a request {phase} the calls: {metric}",
            )
    for metric in ROUTING_FALLBACK_METRICS:
        require(
            routing_after.get(metric) == routing_before.get(metric),
            f"provider-routing fallback metric changed: {metric}",
        )
    require(fallback_before == fallback_after, "fallback counters changed")
    stats = fixture_stats(fixture_stats_url)
    require(not stats["http_mutations"], "an HTTP mutation reached the HA fixture")
    require(not stats["websocket_mutations"], "a WebSocket mutation reached the HA fixture")
    peer_requests_during_engineering = peer_requests() - peer_request_control
    require_equal(
        peer_requests_during_engineering, 0, "Engineering contacted the ha-mcp peer"
    )
    return {
        "engineering_tool_count": len(names),
        "base_engineering_tool_count": len(base_names),
        "optional_exposed_tools": sorted((names - base_names) & optional_on_wire),
        "dynamic_tool_count": len(names - base_names),
        "refused_former_delegated_names": list(refused_names),
        "native_served_reads": native_served,
        "native_search": native_search,
        "provider_routing_snapshots": {"before": routing_before, "after": routing_after},
        "fallback_snapshots": {"before": fallback_before, "after": fallback_after},
        "peer_request_control": peer_request_control,
        "peer_requests_during_engineering": peer_requests_during_engineering,
        "initial_catalog_readiness": readiness,
        "fixture_stats": stats,
    }


async def inspect_operational_backup(
    *,
    upstream_endpoint: str,
    engineering_endpoint: str,
    fixture_stats_url: str,
    ha_url: str,
    ha_token: str,
    expected_upstream_version: str,
    release: Any,
) -> dict[str, Any]:
    """Exercise the public proposal and exact runtime provider against the image."""

    backup_name = (
        f"Exact image governed backup {expected_upstream_version}"
    )
    before = fixture_stats(fixture_stats_url)
    creates_before = len(before.get("operational_backup_creates") or [])
    async with streamablehttp_client(harness_url(engineering_endpoint)) as (
        read,
        write,
        _session_id,
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()
            proposal = decode_tool_result(
                await session.call_tool(
                    "create_backup_plan",
                    {"backup_name": backup_name},
                )
            )
    require(
        proposal.get("success") is True,
        "governed backup proposal failed in the exact image",
    )
    proposal_data = proposal.get("data") or {}
    require(
        proposal_data.get("proposal_only") is True
        and proposal_data.get("provider_dispatch_occurred") is False,
        "governed backup planning did not remain proposal-only",
    )
    after_proposal = fixture_stats(fixture_stats_url)
    require(
        len(after_proposal.get("operational_backup_creates") or [])
        == creates_before,
        "backup planning dispatched an operational write",
    )

    settings = Settings(
        ha_url=ha_url,
        ha_token=ha_token,
        access_secret="synthetic-exact-image-engineering-secret",
        port=0,
        audit_path="/tmp/synthetic-exact-image-audit.jsonl",
        rate_limit_per_minute=1,
        rate_limit_burst=1,
        destructive_services=frozenset(),
        upstream_dashboard_mcp_url=upstream_endpoint,
    )
    # HAMCP-644: backup create is native; it does not select an upstream
    # release, so there is no ha-mcp version or entry to bind here.
    websocket = HomeAssistantWebSocketClient(settings)
    provider = NativeOperationalProvider(websocket)
    gateway = BackupAdministrationGateway(provider, websocket)
    planning = await gateway.planning_evidence()
    provider_evidence = planning.get("provider") or {}
    require(
        provider_evidence.get("provider") == "direct_home_assistant_operational"
        and provider_evidence.get("provider_operation")
        == "ha_ws_backup_generate"
        and provider_evidence.get("fallback_occurred") is False,
        "operational backup provider evidence was not the native contract",
    )
    dispatch_persisted = False

    async def before_dispatch() -> None:
        nonlocal dispatch_persisted
        require(
            not dispatch_persisted,
            "operational dispatch callback ran more than once",
        )
        dispatch_persisted = True

    dispatched = await gateway.create_full_backup(
        backup_name,
        before_dispatch=before_dispatch,
    )
    require(
        dispatch_persisted,
        "operational dispatch did not persist evidence before provider call",
    )
    verification = await gateway.verify_full_backup(
        requested_name=backup_name,
        baseline_ids=list(
            (planning.get("baseline") or {}).get("backup_ids") or []
        ),
        apply_started_at=datetime.now(timezone.utc).isoformat(),
        backup_id=dispatched.backup_id,
        operation_id=dispatched.operation_id,
    )
    require(
        verification.get("status") == "verified",
        "independent backup/info verification did not pass",
    )
    after = fixture_stats(fixture_stats_url)
    creates = after.get("operational_backup_creates") or []
    require(
        len(creates) - creates_before == 1,
        "exactly one governed backup creation was not observed",
    )
    reached = creates[-1]
    require(
        reached
        == {
            "name": backup_name,
            "agent_ids": ["hassio.local"],
            "include_homeassistant": True,
            "include_database": False,
            "include_all_addons": True,
            "password_present": True,
        },
        "the pinned image received arguments outside the reviewed contract",
    )
    # The native provider keeps no dispatch counter; the fixture's own
    # create log above is the one-dispatch proof.
    health = provider.health_snapshot()
    require(
        health.get("fallback_count") == 0
        and health.get("fallback") == "none",
        "operational provider fallback policy changed",
    )
    require(
        not after.get("http_mutations")
        and not after.get("websocket_mutations"),
        "an unreviewed mutation reached the HA fixture",
    )
    return {
        "proposal_only": True,
        "provider": provider_evidence.get("provider"),
        "provider_operation": provider_evidence.get("provider_operation"),
        "observed_create_count": len(creates) - creates_before,
        "verified_backup_id": verification.get("evidence", {}).get(
            "backup_id"
        ),
        "archive_integrity_validated": verification.get(
            "evidence", {}
        ).get("archive_integrity_validated"),
        "fallback_count": health.get("fallback_count"),
        "exact_arguments": reached,
    }


class _AcceptanceLegacyGateway:
    """Unused configuration boundary required by the production service."""


async def inspect_operational_lifecycle(
    *,
    upstream_endpoint: str,
    configured_upstream_endpoint: str,
    expected_upstream_version: str,
    release: Any,
) -> dict[str, Any]:
    """Exercise production upstream planning and recovered verification."""

    settings = Settings(
        ha_url="http://synthetic-home-assistant.invalid",
        ha_token="synthetic-ha-token",
        access_secret="synthetic-exact-image-engineering-secret",
        port=0,
        audit_path="/tmp/synthetic-lifecycle-audit.jsonl",
        rate_limit_per_minute=1,
        rate_limit_burst=1,
        destructive_services=frozenset(),
        upstream_dashboard_mcp_url=configured_upstream_endpoint,
    )
    provider = ReviewedOperationalLifecycleProvider()
    transport = McpReadGatewayTransport(
        upstream_endpoint,
        timeout_seconds=60.0,
        client_version=SERVER_VERSION,
    )
    provider.configure(settings, transport=transport)
    runtime = {
        "upstream_version": expected_upstream_version,
        "upstream_protocol": "2025-03-26",
        "upstream_catalog_fingerprint": (
            release.policy.reviewed_stock_catalog_fingerprint
        ),
        "upstream_admission_status": "admitted_exact",
        "fallback_count": 0,
    }

    async def self_identity() -> SupervisorSelfAddonIdentity:
        return SupervisorSelfAddonIdentity(
            slug="df26dea6_hass_mcp_engineering_beta",
            name="HA MCP Engineering Server Beta",
            version=SERVER_VERSION,
            repository="df26dea6",
        )

    def gateway(process_instance_id: str) -> OperationalLifecycleGateway:
        return OperationalLifecycleGateway(
            provider,
            None,
            None,
            configuration_validator=lambda: None,
            runtime_snapshot=lambda: dict(runtime),
            process_instance_id=process_instance_id,
            self_addon_identity_resolver=self_identity,
        )

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        repository = ChangePlanRepository(root / "plans")
        service = ChangeGovernanceService(
            repository,
            _AcceptanceLegacyGateway(),
            AuditLogger(
                str(root / "audit.jsonl"),
                "synthetic-exact-image-engineering-secret",
            ),
            lifecycle_gateway=gateway("planning-process"),
        )
        proposal = await service.create_addon_restart_plan(
            addon_slug="abcdef12_ha_mcp"
        )
        plan = repository.get(proposal["plan"]["plan_id"])
        require(
            plan is not None and plan.operational is not None,
            "lifecycle plan was not persisted",
        )
        baseline = plan.operational.baseline
        binding = baseline.get("upstream_addon_identity")
        require(
            baseline.get("target_class") == "upstream_ha_mcp_addon",
            "exact-image lifecycle planning misclassified the upstream add-on",
        )
        require(
            isinstance(binding, dict)
            and binding.get("slug") == "abcdef12_ha_mcp"
            and binding.get("endpoint_host") == "abcdef12-ha-mcp"
            and binding.get("installed_version") == expected_upstream_version,
            "exact-image lifecycle planning did not persist the authoritative binding",
        )
        provider_contract = binding.get("provider_contract") or {}
        require(
            all(
                field in provider_contract
                for field in UPSTREAM_PROVIDER_CONTRACT_FIELDS
            ),
            "exact-image lifecycle plan omitted provider readmission fields",
        )
        require(
            "upstream_readmission_when_applicable"
            in plan.operational.verification_contract.get("required", []),
            "exact-image lifecycle plan omitted upstream readmission proof",
        )
        initial_hash = service.plan_hash(plan)
        recovery_seed = await _seed_dispatched_lifecycle_recovery(
            service, proposal["plan"]
        )
        recovered = ChangeGovernanceService(
            ChangePlanRepository(root / "plans"),
            _AcceptanceLegacyGateway(),
            AuditLogger(
                str(root / "audit-recovered.jsonl"),
                "synthetic-exact-image-engineering-secret",
            ),
            lifecycle_gateway=gateway("recovered-process"),
        )
        positive = await recovered.reconcile_operational_plans(
            trigger="startup"
        )
        verified = repository.get(plan.plan_id)
        verified_task = recovered.task_repository.get_for_plan(
            plan.plan_id
        )
        require(
            positive.get("completed") == 1
            and verified is not None
            and verified.status == PlanStatus.APPLIED
            and verified.operational is not None
            and verified_task is not None
            and verified_task.task_id == recovery_seed["task_id"]
            and verified_task.state
            == ExecutionTaskState.SUCCEEDED_VERIFIED
            and len(verified_task.provider_attempts) == 1
            and verified.operational.verification.evidence.get(
                "restart_proof"
            )
            == "upstream_readmission",
            "recovered exact-image lifecycle did not verify exact readmission",
        )
        require(
            recovered.plan_hash(verified) == initial_hash,
            "recovered verification changed the immutable plan hash",
        )

        provider.configure(settings, transport=transport)
        drift_service = ChangeGovernanceService(
            ChangePlanRepository(root / "drift-plans"),
            _AcceptanceLegacyGateway(),
            AuditLogger(
                str(root / "audit-drift.jsonl"),
                "synthetic-exact-image-engineering-secret",
            ),
            lifecycle_gateway=gateway("drift-planning-process"),
        )
        drift_proposal = await drift_service.create_addon_restart_plan(
            addon_slug="abcdef12_ha_mcp"
        )
        drift_plan = drift_service.repository.get(
            drift_proposal["plan"]["plan_id"]
        )
        require(
            drift_plan is not None and drift_plan.operational is not None,
            "binding-drift plan was not persisted",
        )
        await _seed_dispatched_lifecycle_recovery(
            drift_service, drift_proposal["plan"]
        )
        alias_settings = replace(
            settings,
            upstream_dashboard_mcp_url=(
                "http://upstream-alias:18086/"
                "synthetic-upstream-secret/mcp"
            ),
        )
        provider.configure(alias_settings, transport=transport)
        drift_recovered = ChangeGovernanceService(
            ChangePlanRepository(root / "drift-plans"),
            _AcceptanceLegacyGateway(),
            AuditLogger(
                str(root / "audit-drift-recovered.jsonl"),
                "synthetic-exact-image-engineering-secret",
            ),
            lifecycle_gateway=gateway("drift-recovered-process"),
        )
        drift_result = await drift_recovered.reconcile_operational_plans(
            trigger="startup"
        )
        refused = drift_recovered.repository.get(drift_plan.plan_id)
        require(
            drift_result.get("failed") == 1
            and refused is not None
            and refused.status == PlanStatus.VERIFICATION_FAILED
            and refused.operational is not None
            and refused.operational.verification.evidence.get(
                "restart_proof"
            )
            is None,
            "recovered exact-image lifecycle accepted changed binding evidence",
        )

    health = provider.health_snapshot()
    require(
        sum((health.get("dispatch_counts") or {}).values()) == 0
        and health.get("fallback_count") == 0,
        "lifecycle acceptance dispatched a restart or used fallback",
    )
    return {
        "proposal_only": True,
        "target_class": baseline.get("target_class"),
        "restart_proof_requirement": (
            "upstream_readmission"
        ),
        "bound_slug": binding.get("slug"),
        "endpoint_host": binding.get("endpoint_host"),
        "installed_version": binding.get("installed_version"),
        "provider_contract_fields": list(
            UPSTREAM_PROVIDER_CONTRACT_FIELDS
        ),
        "startup_reconciliation_verified": True,
        "binding_drift_refused": True,
        "dispatch_count": 0,
        "fallback_count": health.get("fallback_count"),
    }


async def inspect_approval_notification(
    *,
    engineering_endpoint: str,
    fixture_stats_url: str,
) -> dict[str, Any]:
    """Exercise the baked resolver and advisory notify route end to end."""

    proposed = {
        "alias": "Gateway Fixture",
        "description": "Beta 32 exact-image notification fixture",
        "triggers": [],
        "conditions": [],
        "actions": [],
        "mode": "single",
    }
    async with streamablehttp_client(harness_url(engineering_endpoint)) as (
        read,
        write,
        _session_id,
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()
            created = decode_tool_result(
                await session.call_tool(
                    "create_change_plan",
                    {
                        "title": "Beta 32 exact-image notification",
                        "description": (
                            "Synthetic advisory submission acceptance"
                        ),
                        "operation": "update_automation",
                        "automation_id": "gateway_fixture",
                        "proposed_config": proposed,
                    },
                )
            )
            require(
                created.get("success") is True,
                "exact-image notification plan creation failed",
            )
            created_data = created.get("data") or {}
            plan_id = created_data.get("plan_id")
            plan_hash = created_data.get("plan_hash")
            require(
                isinstance(plan_id, str)
                and isinstance(plan_hash, str),
                "exact-image notification plan identity was incomplete",
            )
            pending = decode_tool_result(
                await session.call_tool(
                    "approve_change_plan",
                    {
                        "plan_id": plan_id,
                        "expected_plan_hash": plan_hash,
                    },
                )
            )
            require(
                pending.get("success") is True,
                "exact-image approval challenge request failed",
            )
            pending_data = pending.get("data") or {}
            challenge_id = pending_data.get("challenge_id")
            require(
                pending_data.get("status") == "approval_pending"
                and isinstance(challenge_id, str),
                "notification delivery changed approval authority",
            )
            notification_projection = (
                pending_data.get("approval_notification") or {}
            )
            require(
                notification_projection.get("authority") == "none",
                "notification projection claimed approval authority",
            )

            expected_ingress_path = (
                "/app/df26dea6_hass_mcp_engineering_beta"
            )
            expected_ios_url = expected_ingress_path
            expected_android_target = expected_ingress_path
            notification_key = (
                "ha_mcp_approval_"
                + hashlib.sha256(challenge_id.encode()).hexdigest()[:24]
            )
            expected_ingress_path_hash = hashlib.sha256(
                expected_ingress_path.encode()
            ).hexdigest()
            expected_ios_url_hash = hashlib.sha256(
                expected_ios_url.encode()
            ).hexdigest()
            expected_android_target_hash = hashlib.sha256(
                expected_android_target.encode()
            ).hexdigest()
            expected_action_target_hash = expected_ingress_path_hash
            expected_tag_hash = hashlib.sha256(
                notification_key.encode()
            ).hexdigest()
            notification_health: dict[str, Any] = {}
            matching_calls: list[dict[str, Any]] = []
            for _attempt in range(100):
                health = decode_tool_result(
                    await session.call_tool(
                        "get_server_health", {"check_ha": False}
                    )
                )
                notification_health = (
                    ((health.get("data") or {}).get("governance") or {}).get(
                        "approval_notifications"
                    )
                    or {}
                )
                current_stats = fixture_stats(fixture_stats_url)
                matching_calls = [
                    call
                    for call in (
                        current_stats.get("approval_notification_calls")
                        or []
                    )
                    if call.get("ingress_path_sha256")
                    == expected_ingress_path_hash
                    and call.get("ios_url_sha256")
                    == expected_ios_url_hash
                    and call.get("android_click_action_sha256")
                    == expected_android_target_hash
                    and call.get("action_uri_sha256")
                    == expected_action_target_hash
                    and call.get("tag_sha256") == expected_tag_hash
                ]
                if (
                    len(matching_calls) == 1
                    and notification_health.get("submitted", 0) >= 1
                ):
                    break
                await asyncio.sleep(0.1)

    after_stats = fixture_stats(fixture_stats_url)
    matching_calls = [
        call
        for call in (
            after_stats.get("approval_notification_calls") or []
        )
        if call.get("ingress_path_sha256")
        == expected_ingress_path_hash
        and call.get("ios_url_sha256") == expected_ios_url_hash
        and call.get("android_click_action_sha256")
        == expected_android_target_hash
        and call.get("tag_sha256") == expected_tag_hash
    ]
    require(
        len(matching_calls) == 1,
        "exact-image notification did not make exactly one allowlisted call",
    )
    call = matching_calls[0]
    require(
        call.get("ingress_path_sha256") == expected_ingress_path_hash
        and call.get("ios_url_sha256") == expected_ios_url_hash,
        "exact-image notification did not carry the exact iOS Ingress link",
    )
    require(
        call.get("android_click_action_sha256")
        == expected_android_target_hash
        and call.get("action_uri_sha256")
        == expected_action_target_hash
        and call.get("action_uri_matches_cross_platform_target") is True
        and call.get("authority_material_present") is False
        and call.get("authentication_required_present") is False,
        "exact-image notification did not satisfy the platform link contract",
    )
    require(
        after_stats.get("supervisor_self_info_payload_bytes", 0)
        > 32 * 1024,
        "exact-image Supervisor self-info fixture was not larger than 32 KiB",
    )
    require(
        after_stats.get("supervisor_self_info_fragment_bytes") == 1024
        and after_stats.get("supervisor_self_info_fragment_count", 0) > 1,
        "exact-image Supervisor self-info fixture was not fragmented",
    )
    rest_reads = after_stats.get("rest_reads") or {}
    require(
        rest_reads.get("/addons/self/info", 0) >= 1,
        "baked Engineering runtime did not use Supervisor self info",
    )
    require(
        notification_health.get("configured") is True
        and notification_health.get("worker_running") is True
        and notification_health.get("submitted", 0) >= 1
        and notification_health.get("delivered") == 0
        and notification_health.get("handset_delivery_observable") is False
        and notification_health.get("failed") == 0
        and notification_health.get("addon_identity_status")
        == "verified_supervisor_self_info"
        and notification_health.get("addon_identity_failure_category")
        is None
        and notification_health.get("authority") == "none"
        and notification_health.get("fallback_count") == 0,
        "exact-image notification health was not successful and advisory",
    )
    return {
        "supervisor_self_info_payload_bytes": after_stats.get(
            "supervisor_self_info_payload_bytes"
        ),
        "supervisor_self_info_fragment_bytes": after_stats.get(
            "supervisor_self_info_fragment_bytes"
        ),
        "supervisor_self_info_fragment_count": after_stats.get(
            "supervisor_self_info_fragment_count"
        ),
        "fragmented_response_fully_consumed": True,
        "supervisor_self_info_requests": rest_reads.get(
            "/addons/self/info"
        ),
        "notification_dispatch_count": len(matching_calls),
        "exact_app_panel_link": True,
        "configured": notification_health.get("configured"),
        "worker_running": notification_health.get("worker_running"),
        "submitted": notification_health.get("submitted"),
        "delivered": notification_health.get("delivered"),
        "handset_delivery_observable": notification_health.get(
            "handset_delivery_observable"
        ),
        "failed": notification_health.get("failed"),
        "addon_identity_status": notification_health.get(
            "addon_identity_status"
        ),
        "addon_identity_failure_category": notification_health.get(
            "addon_identity_failure_category"
        ),
        "authority": notification_health.get("authority"),
        "fallback_count": notification_health.get("fallback_count"),
        "approval_performed": False,
    }


async def run(args: argparse.Namespace) -> dict[str, Any]:
    registry = load_reviewed_upstream_release_registry()
    release = registry.by_version.get(args.expected_upstream_version)
    require(
        release is not None,
        "requested exact-image version has no compiled review entry",
    )
    assert release is not None
    policy = release.policy
    (
        upstream_tools,
        observed_fingerprint,
        upstream_error_envelopes,
    ) = await inspect_upstream(
        args.upstream_endpoint,
        expected_upstream_version=args.expected_upstream_version,
    )
    # Accounted optional names (the YAML reader and its prohibited file
    # siblings) are not stock policy names. A peer either advertises all of a
    # release's accounted optional names or none; the stock checks below run
    # on the remaining catalog. 8.x lanes advertise none, so this is a no-op
    # there (HAMCP-319 section 6.4).
    accounted_optional = frozenset(
        name
        for name in upstream_yaml_reader.optional_names(
            args.expected_upstream_version
        )
        if name not in policy.by_name
    )
    optional_on_wire = frozenset(
        tool["name"] for tool in upstream_tools if tool["name"] in accounted_optional
    )
    require(
        not optional_on_wire or optional_on_wire == accounted_optional,
        "partial optional catalog: "
        f"observed={sorted(optional_on_wire)} accounted={sorted(accounted_optional)}",
    )
    if optional_on_wire:
        upstream_tools = [
            tool for tool in upstream_tools if tool["name"] not in optional_on_wire
        ]
        observed_fingerprint = catalog_fingerprint(upstream_tools)
    require(len(upstream_tools) == policy.reviewed_stock_catalog_tool_count, "stock catalog count mismatch")
    observed_by_name = {tool["name"]: tool for tool in upstream_tools}
    missing_names = sorted(set(policy.by_name) - set(observed_by_name))
    extra_names = sorted(set(observed_by_name) - set(policy.by_name))
    schema_mismatches = sorted(
        name
        for name in set(observed_by_name) & set(policy.by_name)
        if schema_fingerprint(observed_by_name[name]["inputSchema"])
        != policy.by_name[name].input_schema_fingerprint
    )
    require(
        not missing_names and not extra_names and not schema_mismatches,
        "stock policy mismatch: "
        f"missing={missing_names[:20]} extra={extra_names[:20]} "
        f"schema={schema_mismatches[:20]}",
    )
    require(
        observed_fingerprint == policy.reviewed_stock_catalog_fingerprint,
        "stock catalog fingerprint mismatch: "
        f"observed={observed_fingerprint} "
        f"expected={policy.reviewed_stock_catalog_fingerprint}",
    )
    reviewed_descriptions = (
        policy.reviewed_runtime_description_fingerprints_by_name
    )
    description_mismatches = sorted(
        name
        for name, expected in reviewed_descriptions.items()
        if runtime_description_fingerprint(
            observed_by_name[name].get("description")
        )
        != expected
    )
    require(
        not description_mismatches,
        "reviewed runtime description mismatch: "
        f"tools={description_mismatches[:MAX_DIAGNOSTIC_ITEMS]}",
    )
    reviewed_annotations = (
        policy.reviewed_runtime_annotation_fingerprints_by_name
    )
    annotation_mismatches = sorted(
        name
        for name, expected in reviewed_annotations.items()
        if read_annotation_fingerprint(
            policy.by_name[name], observed_by_name[name].get("annotations"),
        )
        != expected
    )
    require(
        not annotation_mismatches,
        "reviewed runtime annotation mismatch: "
        f"tools={annotation_mismatches[:MAX_DIAGNOSTIC_ITEMS]}",
    )
    reviewed_output_schemas = (
        policy.reviewed_runtime_output_schema_fingerprints_by_name
    )
    output_schema_mismatches: list[str] = []
    for name, expected in reviewed_output_schemas.items():
        observed_schema = observed_by_name[name].get("outputSchema")
        try:
            actual = (
                schema_fingerprint(observed_schema)
                if isinstance(observed_schema, dict)
                else None
            )
        except (TypeError, ValueError, OverflowError):
            actual = None
        if actual != expected:
            output_schema_mismatches.append(name)
    require(
        not output_schema_mismatches,
        "reviewed runtime output-schema mismatch: "
        f"tools={output_schema_mismatches[:MAX_DIAGNOSTIC_ITEMS]}",
    )
    require(
        policy.classification_counts
        == EXPECTED_STOCK_COUNTS_BY_VERSION.get(args.expected_upstream_version),
        "stock classification counts mismatch",
    )
    engineering = await inspect_engineering(
        args.engineering_endpoint,
        args.fixture_stats_url,
        policy=policy,
        optional_on_wire=optional_on_wire,
        peer_requests=lambda: runners.peer_request_count(runners.PEER_CONTAINER),
    )
    operational_backup = await inspect_operational_backup(
        upstream_endpoint=args.upstream_endpoint,
        engineering_endpoint=args.engineering_endpoint,
        fixture_stats_url=args.fixture_stats_url,
        ha_url=args.ha_url,
        ha_token=args.ha_token,
        expected_upstream_version=args.expected_upstream_version,
        release=release,
    )
    if args.expected_upstream_version in APP_TOOL_TRANSITION_VERSIONS:
        held_settings = Settings(
            ha_url=args.ha_url,
            ha_token=args.ha_token,
            access_secret="synthetic-exact-image-engineering-secret",
            port=0,
            audit_path="/tmp/synthetic-held-provider-audit.jsonl",
            rate_limit_per_minute=1,
            rate_limit_burst=1,
            destructive_services=frozenset(),
            upstream_dashboard_mcp_url=args.upstream_endpoint,
        )
        operational_lifecycle = await held_operational_provider_acceptance(
            release,
            endpoint=args.upstream_endpoint,
            fixture_stats_url=args.fixture_stats_url,
            settings=held_settings,
        )
    else:
        operational_lifecycle = await inspect_operational_lifecycle(
            upstream_endpoint=args.upstream_endpoint,
            configured_upstream_endpoint=(
                args.configured_upstream_endpoint
            ),
            expected_upstream_version=args.expected_upstream_version,
            release=release,
        )
    approval_notification = await inspect_approval_notification(
        engineering_endpoint=args.engineering_endpoint,
        fixture_stats_url=args.fixture_stats_url,
    )
    return {
        "result": "PASS",
        "upstream_version": args.expected_upstream_version,
        "observed_catalog_count": len(upstream_tools),
        "observed_catalog_fingerprint": observed_fingerprint,
        "observed_optional_tools": sorted(optional_on_wire),
        "reviewed_runtime_description_fingerprint_count": len(
            reviewed_descriptions
        ),
        "reviewed_runtime_annotation_fingerprint_count": len(
            reviewed_annotations
        ),
        "reviewed_runtime_output_schema_fingerprint_count": len(
            reviewed_output_schemas
        ),
        "upstream_error_envelopes": upstream_error_envelopes,
        "classification_counts": policy.classification_counts,
        "operational_backup": operational_backup,
        "operational_lifecycle": operational_lifecycle,
        "approval_notification": approval_notification,
        **engineering,
    }


def main() -> None:
    for logger_name in ("mcp.client.streamable_http", "httpx", "httpcore"):
        logger = logging.getLogger(logger_name)
        logger.disabled = True
        logger.propagate = False
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream-endpoint", required=True)
    parser.add_argument(
        "--configured-upstream-endpoint", required=True
    )
    parser.add_argument("--expected-upstream-version", required=True)
    parser.add_argument("--engineering-endpoint", required=True)
    parser.add_argument("--fixture-stats-url", required=True)
    parser.add_argument("--ha-url", required=True)
    parser.add_argument("--ha-token", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = asyncio.run(
            asyncio.wait_for(run(args), timeout=ACCEPTANCE_TIMEOUT_SECONDS)
        )
    except Exception as exc:
        # The step ignores this script's exit code, so the line reaches the job
        # log without uploading the result file. Endpoints carry the access
        # secret in their path; the token and those paths never print, in the
        # line or in the result file.
        secrets = (
            *endpoint_secrets(
                args.upstream_endpoint,
                args.configured_upstream_endpoint,
                args.engineering_endpoint,
            ),
            args.ha_token,
        )
        failure = _bounded_failure_result(exc, secrets=secrets)
        print(failure_line(exc, secrets=secrets), file=sys.stderr)
        args.output.write_text(
            json.dumps(failure, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        raise SystemExit(
            "exact-image read gateway acceptance failed; "
            "see the bounded result artifact"
        ) from None
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        "exact-image read gateway acceptance: PASS "
        f"({result['observed_catalog_count']} advertised by ha-mcp, "
        f"{result['dynamic_tool_count']} delegated, "
        f"{result['peer_requests_during_engineering']} requests from Engineering)"
    )


if __name__ == "__main__":
    main()
