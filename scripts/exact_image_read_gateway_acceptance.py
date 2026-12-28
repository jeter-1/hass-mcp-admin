"""Exact-image acceptance: Engineering serves its own tools, and only those.

This script is intentionally transport-level.  CI starts the current
Engineering image and the synthetic read-only HA fixture before invoking it.

HAMCP-652 (release 2.21.0): ha-mcp is gone. Every read it once served is
refused as an unknown tool without a request to Home Assistant, and the native
reads, a governed backup and the approval notification work through the image.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import sys
import traceback
from types import MappingProxyType
from typing import Any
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
from ha_mcp_engineering.capabilities import (  # noqa: E402
    FORMER_DELEGATED_READ_NAMES,
)
from ha_mcp_engineering.clients.websocket import (  # noqa: E402
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.operational import (  # noqa: E402
    BackupAdministrationGateway,
)
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalProvider,
)
from ha_mcp_engineering.search.public_schema import schema_fingerprint  # noqa: E402
from ha_mcp_engineering.skill_library import (  # noqa: E402
    SKILL_ENTRY,
    SKILL_NAME,
    shipped as shipped_skill_library,
)
from ha_mcp_engineering.tools import skill_guide as native_skill_guide  # noqa: E402
from ha_mcp_engineering.version import SERVER_VERSION  # noqa: E402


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


# The optional file tools of ha-mcp 9.2.0. Engineering never listed them, so they
# are not former reads; the lane still proves that each one is refused.
FORMER_FILE_TOOLS = frozenset(
    {"ha_delete_file", "ha_list_files", "ha_read_file", "ha_write_file"}
)


def former_delegated_names(base_names: frozenset[str] | set[str]) -> tuple[str, ...]:
    """The names ha-mcp's reads were listed under, and its file tools.

    A name an Engineering-native tool owns was listed under the ``ha_mcp__``
    alias; the plain name is the native tool and stays callable.
    """

    aliases = {f"{ALIAS_PREFIX}{name}" for name in base_names if name.startswith("ha_")}
    return tuple(
        sorted(((FORMER_DELEGATED_READ_NAMES | FORMER_FILE_TOOLS) - base_names) | aliases)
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


# The name prefix a delegated ha-mcp read used to carry beside a native tool.
ALIAS_PREFIX = "ha_mcp__"
ACCEPTANCE_TIMEOUT_SECONDS = 120
MAX_DIAGNOSTIC_ITEMS = 32
MAX_FAILURE_MESSAGE_CHARS = 512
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
) -> dict[str, Any]:
    """Engineering's catalog, health, refusals and native reads over the wire."""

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
            # one does not reach Home Assistant.
            refused_names = former_delegated_names(base_names)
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
    return {
        "engineering_tool_count": len(names),
        "base_engineering_tool_count": len(base_names),
        "dynamic_tool_count": len(names - base_names),
        "refused_former_delegated_names": list(refused_names),
        "native_served_reads": native_served,
        "native_search": native_search,
        "provider_routing_snapshots": {"before": routing_before, "after": routing_after},
        "fallback_snapshots": {"before": fallback_before, "after": fallback_after},
        "initial_catalog_readiness": readiness,
        "fixture_stats": stats,
    }


async def inspect_operational_backup(
    *,
    engineering_endpoint: str,
    fixture_stats_url: str,
    ha_url: str,
    ha_token: str,
) -> dict[str, Any]:
    """Exercise the public proposal and exact runtime provider against the image."""

    backup_name = "Exact image governed backup"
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
    )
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
    engineering = await inspect_engineering(
        args.engineering_endpoint,
        args.fixture_stats_url,
    )
    operational_backup = await inspect_operational_backup(
        engineering_endpoint=args.engineering_endpoint,
        fixture_stats_url=args.fixture_stats_url,
        ha_url=args.ha_url,
        ha_token=args.ha_token,
    )
    approval_notification = await inspect_approval_notification(
        engineering_endpoint=args.engineering_endpoint,
        fixture_stats_url=args.fixture_stats_url,
    )
    return {
        "result": "PASS",
        "operational_backup": operational_backup,
        "approval_notification": approval_notification,
        **engineering,
    }


def main() -> None:
    for logger_name in ("mcp.client.streamable_http", "httpx", "httpcore"):
        logger = logging.getLogger(logger_name)
        logger.disabled = True
        logger.propagate = False
    parser = argparse.ArgumentParser()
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
        secrets = (*endpoint_secrets(args.engineering_endpoint), args.ha_token)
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
        f"({result['engineering_tool_count']} native tools, "
        f"{len(result['refused_former_delegated_names'])} former ha-mcp names refused)"
    )


if __name__ == "__main__":
    main()
