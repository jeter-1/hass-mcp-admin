"""Public read-only best-practices skill guide (HAMCP-640, D28, release 2.16.0).

``ha_get_skill_guide`` returns the Home Assistant best-practices skill that
Engineering ships inside its own package (``skill_library/``: a verbatim,
digest-pinned copy of the upstream skill, MIT, see ``ATTRIBUTION.md``). Nothing
is dispatched to an upstream, nothing is read from the network and nothing is
read from outside the shipped files: a caller-supplied name is matched against
the closed set the pinned manifest lists and is never joined into a path.

Three tiers, each complete on its own: no arguments list the skills; ``skill``
lists its files; ``skill`` and ``file`` return one file. The tool returns guide
text only. A refused value is never reflected, and a library that fails its
digest check refuses every call (``skill_library_unavailable``).
"""

from __future__ import annotations

import logging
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
from ..skill_library import (
    SOURCE_COMMIT,
    SOURCE_REPOSITORY,
    Library,
    SkillLibraryError,
    shipped,
)
from ..tool_framework import run_structured, timing_since
from . import compatibility

_LOGGER = logging.getLogger(__name__)

NAME = "ha_get_skill_guide"
TITLE = "Read Home Assistant Best-Practices Guide"
SUMMARY = "Returned the requested best-practices guide content."
DATA_PROVIDERS = ("shipped_skill_library",)
FAILURE_ERROR = "SkillGuideError"
URI_PREFIX = "skill://"
MAX_ARGUMENT_CHARS = 256

PUBLIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "skill": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": (
                "Skill name from the no-argument listing (for example "
                "'home-assistant-best-practices'). Omit it to list the skills."
            ),
        },
        "file": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": (
                "File path within the skill, as the file listing shows it "
                "(for example 'SKILL.md' or 'references/automation-actions.md'). "
                "Requires skill; omit it to list the skill's files."
            ),
        },
    },
}

DESCRIPTION = (
    "Read the Home Assistant best-practices guide that ships inside Engineering "
    "(read-only).\n"
    "- No arguments: list the available skills with their descriptions and file "
    "counts.\n"
    "- skill: list that skill's files with their sizes.\n"
    "- skill and file: return one file, for example SKILL.md first, then the "
    "reference files it points to.\n"
    "- Only the shipped files are readable; nothing is read from Home Assistant, "
    "the network or any other path, and no name is turned into a path. The text "
    "is a verbatim, digest-pinned copy of the upstream skill (MIT; source and "
    "commit are in the response).\n"
    "- The tool returns guide text only; it changes nothing."
)

ANNOTATIONS = ToolAnnotations(
    title=TITLE, readOnlyHint=True, destructiveHint=False, idempotentHint=True,
    openWorldHint=False,
)

OVERSIZE_WARNING = (
    "The file is larger than the response bound and the content was shortened; "
    "raise the response size limit to receive it whole."
)
# The response envelope (timing, metadata, source block) is far below this.
_ENVELOPE_RESERVE = 4_000

ARGUMENTS_INVALID = "skill_arguments_invalid"
SKILL_REQUIRED = "skill_required_for_file"
SKILL_UNKNOWN = "skill_unknown"
FILE_NOT_FOUND = "skill_file_not_found"
LIBRARY_UNAVAILABLE = "skill_library_unavailable"

# code -> (failure category, fixed public message)
FAILURES: dict[str, tuple[str, str]] = {
    ARGUMENTS_INVALID: (
        "invalid_request",
        "Arguments must be skill and file, each a string or omitted.",
    ),
    SKILL_REQUIRED: ("invalid_request", "A file can only be read together with its skill."),
    SKILL_UNKNOWN: (
        "resource_not_found",
        "The skill is not shipped; call with no arguments to list the skills.",
    ),
    FILE_NOT_FOUND: (
        "resource_not_found",
        "The file is not part of the skill; call with only skill to list its files.",
    ),
    LIBRARY_UNAVAILABLE: ("source_failed", "The shipped skill library is not intact."),
}
RETRYABLE_CODES: frozenset[str] = frozenset()


def validate_arguments(arguments: Any) -> tuple[tuple[str | None, str | None] | None, str | None]:
    """``((skill, file), None)`` when accepted, else ``(None, refusal_code)``.

    A refused value is never part of the result. Presence alone is checked
    here; whether the name is shipped is answered from the library.
    """

    if type(arguments) is not dict or not set(arguments) <= {"skill", "file"}:
        return None, ARGUMENTS_INVALID
    values: dict[str, str | None] = {}
    for key in ("skill", "file"):
        value = arguments.get(key)
        if value is not None and (
            type(value) is not str or not value or len(value) > MAX_ARGUMENT_CHARS
        ):
            return None, ARGUMENTS_INVALID
        values[key] = value
    if values["skill"] is None and values["file"] is not None:
        return None, SKILL_REQUIRED
    return (values["skill"], values["file"]), None


def audit_parameters(parameters: Any) -> dict:
    """Closed audit values: shipped names only, otherwise presence flags.

    A name that is not part of the shipped set is caller content and is never
    copied, only counted as supplied.
    """

    given = parameters if type(parameters) is dict else {}
    result: dict[str, Any] = {
        "tier": "inventory", "provider": "engineering", "fallback": "none",
    }
    parsed, refusal = validate_arguments(parameters)
    if refusal == ARGUMENTS_INVALID:
        result.update(
            {"validation": "rejected",
             "argument_fields": sorted({"skill", "file"}.intersection(given)),
             "unknown_fields_present": any(key not in ("skill", "file") for key in given)})
        result["tier"] = "rejected"
        return result
    try:
        library = shipped()
    except SkillLibraryError:
        library = None
    skill_name, file_name = parsed if parsed else (given.get("skill"), given.get("file"))
    skill = library.skill(skill_name) if library and isinstance(skill_name, str) else None
    result["skill"] = skill.name if skill else None
    result["skill_supplied"] = skill_name is not None
    result["file_supplied"] = file_name is not None
    if skill and isinstance(file_name, str) and skill.file(file_name):
        result["file"] = file_name
    else:
        result["file"] = None
    result["tier"] = ("file" if file_name is not None
                      else "file_list" if skill_name is not None else "inventory")
    return result


def skill_guide_policy_allows_read() -> bool:
    """The route is Engineering-native with no fallback (HAMCP-640, D28)."""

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


def _source() -> dict[str, str]:
    return {"repository": SOURCE_REPOSITORY, "commit": SOURCE_COMMIT, "license": "MIT"}


def _data(library: Library, skill_name: str | None, file_name: str | None) -> tuple[dict | None, str | None]:
    """The tier's data, or ``(None, failure_code)``."""

    if skill_name is None:
        return {
            "success": True,
            "skills": [
                {"name": skill.name, "description": skill.description,
                 "file_count": len(skill.files),
                 "total_bytes": sum(entry.size for entry in skill.files)}
                for skill in library.skills
            ],
            "source": _source(),
        }, None
    skill = library.skill(skill_name)
    if skill is None:
        return None, SKILL_UNKNOWN
    if file_name is None:
        return {
            "success": True,
            "skill": skill.name,
            "files": [{"file": entry.path, "bytes": entry.size} for entry in skill.files],
            "source": _source(),
        }, None
    entry = skill.file(file_name)
    if entry is None:
        return None, FILE_NOT_FOUND
    return {
        "success": True,
        "skill": skill.name,
        "file": entry.path,
        "uri": f"{URI_PREFIX}{skill.name}/{entry.path}",
        "bytes": entry.size,
        "sha256": entry.sha256,
        "content": entry.text,
        "source": _source(),
    }, None


async def ha_get_skill_guide(arguments: Any) -> str:
    """One native read; every refusal and failure is a closed ``skill_*`` code."""

    started = time.perf_counter()
    parsed, refusal = validate_arguments(arguments)
    if refusal is not None:
        return _failure(refusal, started)
    skill_name, file_name = parsed
    telemetry = current_telemetry()
    metadata = {"provider": "engineering", "data_providers": list(DATA_PROVIDERS),
                "fallback": "none", "fallback_occurred": False, "upstream_calls": 0}
    if not skill_guide_policy_allows_read():
        async def prohibited():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        return await run_structured(NAME, SUMMARY, prohibited, metadata=metadata,
                                    response_limit=_response_limit())
    try:
        library = shipped()
    except SkillLibraryError as exc:
        log_event(_LOGGER, logging.ERROR, "skill_library_not_intact",
                  "The shipped skill library failed its integrity check.",
                  context={"cause": exc.cause})
        return _failure(LIBRARY_UNAVAILABLE, started)
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(_LOGGER, logging.ERROR, "skill_library_load_failed",
                  "The shipped skill library could not be loaded.",
                  context={"error_type": type(exc).__name__})
        return _failure(LIBRARY_UNAVAILABLE, started)
    data, code = _data(library, skill_name, file_name)
    if code is not None:
        return _failure(code, started)
    warnings: list[str] = []
    oversize = dump_json_with_truncation(data, _response_limit() - _ENVELOPE_RESERVE)[1]
    if oversize:
        warnings.append(OVERSIZE_WARNING)
    if telemetry:
        telemetry.completeness = "partial" if oversize else "complete"
        telemetry.result_status = "partial" if oversize else "success"
    metadata["completeness"] = "partial" if oversize else "complete"
    return await run_structured(NAME, SUMMARY, lambda: data, metadata=metadata,
                                warnings=warnings, response_limit=_response_limit())


class NativeSkillGuideTool(Tool):
    """The advertised schema is the reviewed one; the boundary validates the
    raw arguments, so the SDK never coerces or discards a field."""

    async def run(self, arguments: dict[str, Any], context: Any = None,
                  convert_result: bool = False) -> Any:
        del context
        rendered = await ha_get_skill_guide(arguments)
        return self.fn_metadata.convert_result(rendered) if convert_result else rendered


def registered_tool() -> Tool:
    async def placeholder(**arguments):
        del arguments
        raise RuntimeError("native_skill_guide_placeholder_must_not_execute")

    base = Tool.from_function(placeholder, name=NAME, description=DESCRIPTION,
                              annotations=ANNOTATIONS)
    return NativeSkillGuideTool(
        fn=base.fn, name=base.name, description=base.description,
        parameters=deepcopy(PUBLIC_SCHEMA), fn_metadata=base.fn_metadata,
        is_async=True, context_kwarg=None, annotations=ANNOTATIONS,
    )
