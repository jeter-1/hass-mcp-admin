"""Public read-only configuration YAML read (HAMCP-642, release 2.16.0).

``ha_config_get_yaml`` reads one dotted mapping-key path of the mounted
``configuration.yaml`` through the one native YAML reader of
``search/config_files.py``: includes followed inside the mount, packages
merged into their domain, YAML 1.1 semantics as Home Assistant loads them.
A ``!secret`` or ``!env_var`` is named and never resolved, ``secrets.yaml``
is never opened, and a credential value never leaves the reader. Nothing is
dispatched to an upstream and nothing falls back to one.

The argument boundary is the ingress contract of the tool it replaces
(closed keys, strings only, the path pattern, no credential-shaped segment,
no other file), checked on the raw arguments before SDK coercion; a refused
value is never reflected. A refusal and a read failure keep the public
``yaml_*`` codes.
"""

from __future__ import annotations

import logging
import re
import time
from copy import deepcopy
from typing import Any

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations

from ..errors import ErrorCode, GovernanceError
from ..logging_config import log_event
from ..models import FailureResponse
from ..models.responses import dump_json_with_truncation
from ..providers import routing as provider_routing
from ..providers.models import ProviderCapability
from ..request_context import current_request_id, current_telemetry
from ..search import config_files
from ..search.yaml_redaction import is_credential_key
from ..tool_framework import run_structured, timing_since
from . import compatibility
from .search import SEARCH

_LOGGER = logging.getLogger(__name__)

NAME = "ha_config_get_yaml"
TITLE = "Read YAML Config Fragment"
SUMMARY = "Returned the requested configuration YAML path."
ALLOWED_FILE = "configuration.yaml"
DATA_PROVIDERS = (config_files.NATIVE_YAML_PROVIDER,)
FAILURE_ERROR = "YamlConfigReadError"

YAML_PATH_PATTERN = (
    r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}(\.[A-Za-z0-9_][A-Za-z0-9_-]{0,63}){0,7}$"
)
_YAML_PATH = re.compile(YAML_PATH_PATTERN)

PUBLIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["yaml_path"],
    "properties": {
        "yaml_path": {
            "type": "string",
            "pattern": YAML_PATH_PATTERN,
            "description": (
                "Dotted mapping-key path in configuration.yaml, e.g. 'recorder' "
                "or 'homeassistant.customize'. List indices are not supported. "
                "Paths naming a credential key (password, token, api_key, pin, "
                "code, ...) are refused; read the parent instead."
            ),
        },
        "file": {
            "type": "string",
            "enum": [ALLOWED_FILE],
            "default": ALLOWED_FILE,
            "description": "Only configuration.yaml is the root of the read.",
        },
    },
}

DESCRIPTION = (
    "Read one mapping-key path of configuration.yaml as Home Assistant loads "
    "it (read-only).\n"
    "- The root is configuration.yaml; every other file, including "
    "secrets.yaml, is refused as an argument. Files the root includes "
    "(!include, !include_dir_*) and packages are followed inside the "
    "configuration mount and merged as Home Assistant does, with YAML 1.1 "
    "semantics (for example on/off/yes/no are booleans, so a key written "
    "\"on:\" appears as the key \"True\", as it does to Home Assistant).\n"
    "- data.value is the parsed value, data.found says whether the path "
    "exists, data.includes_followed, data.files_read and data.packages_merged "
    "say where it came from, data.not_read names what was not read "
    "(secrets_yaml_not_opened, env_var_not_resolved, outside_mount, "
    "unreadable) and data.completeness says complete or partial.\n"
    "- !secret and !env_var become {\"secret_ref\": name} and "
    "{\"env_var_ref\": name} markers; a value or an !env_var default is never "
    "resolved or returned, and secrets.yaml is never opened.\n"
    "- Credential-shaped keys, connection strings and credential text are "
    "redacted whole (best effort; this over-redacts, for example most URLs "
    "and any text mentioning a token, auth or session). Selecting a "
    "credential-shaped path is refused.\n"
    "- Engineering makes no write or service call and no Home Assistant "
    "call; the file is read from the read-only configuration mount."
)

BEST_EFFORT_WARNING = (
    "Redaction is best effort: a credential under an innocent key with no "
    "credential word in its text is not recognized."
)

OVERSIZE_WARNING = (
    "The value is larger than the response bound and was omitted; read a "
    "deeper yaml_path (for example one key below it)."
)
# The response envelope (timing, metadata, warnings) is far below this.
_ENVELOPE_RESERVE = 4_000

ANNOTATIONS = ToolAnnotations(
    title=TITLE, readOnlyHint=True, destructiveHint=False, idempotentHint=True,
    openWorldHint=False,
)

ARGUMENTS_INVALID = "yaml_read_arguments_invalid"
FILE_NOT_ALLOWED = "yaml_file_not_allowed"
PATH_INVALID = "yaml_path_invalid"
PATH_SENSITIVE = "yaml_path_sensitive"
FILE_NOT_FOUND = "yaml_file_not_found"
PARSE_ERROR = "yaml_parse_error"
READ_FAILED = "yaml_read_failed"

# code -> (failure category, fixed public message)
FAILURES: dict[str, tuple[str, str]] = {
    ARGUMENTS_INVALID: (
        "invalid_request",
        "Arguments must be yaml_path and optionally file, both strings.",
    ),
    FILE_NOT_ALLOWED: ("invalid_request", "Only configuration.yaml is readable."),
    PATH_INVALID: (
        "invalid_request",
        "yaml_path must be a dotted mapping-key path of at most eight segments.",
    ),
    PATH_SENSITIVE: (
        "invalid_request",
        "yaml_path names a credential-shaped key; read the parent instead.",
    ),
    FILE_NOT_FOUND: ("resource_not_found", "configuration.yaml was not found."),
    PARSE_ERROR: ("source_failed", "configuration.yaml could not be parsed as YAML."),
    READ_FAILED: ("source_failed", "The configuration read failed."),
}
RETRYABLE_CODES = frozenset({READ_FAILED})


def validate_arguments(arguments: Any) -> tuple[str | None, str | None]:
    """``(yaml_path, None)`` when accepted, else ``(None, refusal_code)``.

    The refused value is never part of the result.
    """

    if type(arguments) is not dict or not set(arguments) <= {"yaml_path", "file"}:
        return None, ARGUMENTS_INVALID
    if any(type(value) is not str for value in arguments.values()):
        return None, ARGUMENTS_INVALID
    if "yaml_path" not in arguments:
        return None, ARGUMENTS_INVALID
    if "file" in arguments and arguments["file"] != ALLOWED_FILE:
        return None, FILE_NOT_ALLOWED
    yaml_path = arguments["yaml_path"]
    if not _YAML_PATH.fullmatch(yaml_path):
        return None, PATH_INVALID
    if any(is_credential_key(segment.lower()) for segment in yaml_path.split(".")):
        return None, PATH_SENSITIVE
    return yaml_path, None


def audit_parameters(parameters: Any, known_secrets: tuple[str, ...] = ()) -> dict:
    """Closed audit values: the validated path, or the refusal and field names.

    A refused value is never copied, and a path that contains a configured
    secret is not recorded.
    """

    yaml_path, refusal = validate_arguments(parameters)
    if refusal is not None:
        # Unknown field names are caller content: only the two public names.
        known = {"yaml_path", "file"}
        given = parameters if type(parameters) is dict else {}
        return {"validation": "rejected",
                "argument_fields": sorted(known.intersection(given)),
                "unknown_fields_present": any(key not in known for key in given),
                "provider": "engineering", "fallback": "none"}
    if any(secret and secret in yaml_path
           for secret in (*known_secrets, *SEARCH.known_secrets)):
        yaml_path = None
    return {"yaml_path": yaml_path, "provider": "engineering", "fallback": "none"}


def yaml_config_policy_allows_read() -> bool:
    """The route is Engineering-native with no fallback (HAMCP-642)."""

    decision = provider_routing.routing_for_tool(NAME)
    return (
        decision.capability == ProviderCapability.CONFIGURATION_DEFINITIONS
        and decision.route == provider_routing.CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def _response_limit() -> int:
    return min(60_000, compatibility.SETTINGS.response_size_limit)


def _failure(code: str, started: float) -> str:
    category, message = FAILURES[code]
    telemetry = current_telemetry()
    if telemetry:
        telemetry.error_code = code
        telemetry.result_status = "failure"
        telemetry.completeness = "failed"
    return FailureResponse(
        operation=NAME,
        error=FAILURE_ERROR,
        error_code=code,
        message=message,
        details={"failure_category": category},
        retryable=code in RETRYABLE_CODES,
        metadata={"provider": "engineering", "data_providers": list(DATA_PROVIDERS),
                  "fallback": "none", "fallback_occurred": False},
        timing=timing_since(started),
        request_id=current_request_id(),
    ).to_json(_response_limit())


async def ha_config_get_yaml(arguments: Any) -> str:
    """One native read; every refusal and failure is a closed ``yaml_*`` code."""

    started = time.perf_counter()
    yaml_path, refusal = validate_arguments(arguments)
    if refusal is not None:
        return _failure(refusal, started)
    telemetry = current_telemetry()
    metadata = {"provider": "engineering", "data_providers": list(DATA_PROVIDERS),
                "fallback": "none", "fallback_occurred": False,
                "upstream_calls": 0}
    if not yaml_config_policy_allows_read():
        async def prohibited():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        return await run_structured(NAME, SUMMARY, prohibited, metadata=metadata,
                                    response_limit=_response_limit())
    try:
        outcome, _status, _files = await config_files.read_native_yaml_path(
            yaml_path, SEARCH.known_secrets, config_files.DEFAULT_BASES, time.monotonic,
        )
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(_LOGGER, logging.WARNING, "config_yaml_tool_read_failed",
                  "Configuration YAML tool read failed unexpectedly.",
                  context={"error_type": type(exc).__name__})
        return _failure(READ_FAILED, started)
    if outcome.get("success") is not True:
        code = outcome.get("error_code")
        return _failure(code if code in FAILURES else READ_FAILED, started)
    data = outcome["data"]
    warnings = [BEST_EFFORT_WARNING]
    oversize = dump_json_with_truncation(data, _response_limit() - _ENVELOPE_RESERVE)[1]
    if oversize:
        warnings.append(OVERSIZE_WARNING)
    partial = oversize or data.get("completeness") == "partial"
    if telemetry:
        telemetry.completeness = "partial" if partial else "complete"
        telemetry.result_status = "partial" if partial else "success"
    metadata["completeness"] = "partial" if partial else "complete"
    return await run_structured(NAME, SUMMARY, lambda: data, metadata=metadata,
                                warnings=warnings,
                                response_limit=_response_limit())


class NativeYamlConfigTool(Tool):
    """The advertised schema is the reviewed one; the boundary validates the
    raw arguments, so the SDK never coerces or discards a field."""

    async def run(self, arguments: dict[str, Any], context: Any = None,
                  convert_result: bool = False) -> Any:
        del context
        rendered = await ha_config_get_yaml(arguments)
        return self.fn_metadata.convert_result(rendered) if convert_result else rendered


def registered_tool() -> Tool:
    async def placeholder(**arguments):
        del arguments
        raise RuntimeError("native_yaml_config_placeholder_must_not_execute")

    base = Tool.from_function(placeholder, name=NAME, description=DESCRIPTION,
                              annotations=ANNOTATIONS)
    return NativeYamlConfigTool(
        fn=base.fn, name=base.name, description=base.description,
        parameters=deepcopy(PUBLIC_SCHEMA), fn_metadata=base.fn_metadata,
        is_async=True, context_kwarg=None, annotations=ANNOTATIONS,
    )
