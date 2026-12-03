"""Public read-only script configuration (HAMCP-592 PR-5, 2.14.0 sheet B5).

The native twin of ha-mcp 9.2.0's script config read, which stays until
its config_hash gap closes (B8). It reads the stored body under the
script's storage key, then the configuration Home Assistant has loaded when
nothing is stored. The entity registry row that names the storage key and
category is read only under this tool's own Core lease
(``compatibility._under_enrichment_lease``, as ``get_automation_config``);
when that is not admitted, the key passed is read and nothing leased is
served. The input boundary validates the raw arguments before SDK coercion
and never reflects a refused value. Nothing falls back to a delegated read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, Any

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import Field

from ..clients.paths import UnsafeRequestPathError, rest_path
from ..errors import EntityNotFoundError, ErrorCode, GovernanceError, HomeAssistantApiError
from ..identifiers import SCRIPT_ID_PATTERN
from ..providers import routing as provider_routing
from ..providers.models import ProviderCapability
from ..request_context import current_telemetry
from ..tool_framework import run_structured
from . import compatibility

NAME = "get_script_config"
SUMMARY = "Returned the requested script configuration."
DATA_PROVIDERS = ("direct_ha_api",)
_PREFIX = "script."
# script.<key> must stay an entity_id the loaded read accepts (121 + 7 = 128).
_SCRIPT_KEY = re.compile(r"[a-z0-9_]{1,121}\Z", re.ASCII)
MAX_SCRIPT_ID_CHARS = len(_PREFIX) + 121

_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)


def script_config_policy_allows_read() -> bool:
    """The route is Engineering-native with no fallback (checked here, not in routing.py)."""
    decision = provider_routing.routing_for_tool(NAME)
    return (
        decision.capability == ProviderCapability.CONFIGURATION_DEFINITIONS
        and decision.route == provider_routing.CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def _script_key(script_id: Any) -> str:
    """The key of ``<key>`` or ``script.<key>``; anything else is refused unreflected."""
    if type(script_id) is str:
        key = script_id[len(_PREFIX):] if script_id.startswith(_PREFIX) else script_id
        if _SCRIPT_KEY.fullmatch(key):
            return key
    raise UnsafeRequestPathError("invalid_identifier", field="script_id")


def _storage_key(entry: Mapping) -> str | None:
    """The row's unique_id when it is a script storage key."""
    unique_id = entry.get("unique_id")
    return unique_id if type(unique_id) is str and SCRIPT_ID_PATTERN.fullmatch(unique_id) else None


def _malformed(category: str, method: str) -> HomeAssistantApiError:
    return HomeAssistantApiError(
        details={"method": method, "endpoint_category": category, "status": "malformed_response"}
    )


async def _resolve(entity_id: str, key: str, notes: list[str]) -> tuple[str, str | None]:
    """The storage key and category the script's own registry row names.

    Read under the enrichment lease. Not admitted, or failing, the key passed
    is returned with no category, and the note says why.
    """
    leased: dict[str, Any] = {"key": key, "category": None}

    async def read(frame) -> None:
        try:
            reply = await frame({"type": "config/entity_registry/get_entries", "entity_ids": [entity_id]})
            if not isinstance(reply, dict) or set(reply) != {entity_id}:
                raise compatibility._entity_malformed()
            entry = compatibility._checked_entry(entity_id, reply[entity_id])
        except compatibility._NotAdmitted:
            raise
        except Exception:
            entry = None
        if entry is None or entry.get("platform") != "script":
            notes.append("entity_row_unavailable")
            return
        # _checked_entry refused any category value that is not a string.
        leased["category"] = entry.get("categories", {}).get("script")
        stored = _storage_key(entry)
        if stored is None:
            notes.append("storage_key_not_resolved")
        else:
            leased["key"] = stored

    try:
        admitted = await compatibility._under_enrichment_lease(read)
    except Exception:
        notes[:] = ["enrichment_failed"]
        return key, None
    if not admitted:
        notes[:] = ["enrichment_not_admitted"]
        return key, None
    return leased["key"], leased["category"]


async def _read(key: str, entity_id: str) -> tuple[Mapping, str]:
    """The stored body, or the loaded config when nothing is stored (a 404 only)."""
    telemetry = current_telemetry()
    error_code = telemetry.error_code if telemetry else None
    try:
        body = await compatibility.rest("GET", rest_path("/config/script/config/{}", key))
    except HomeAssistantApiError as exc:
        if exc.details.get("status") != 404:
            raise
        # Nothing stored is not the call's error.
        if telemetry:
            telemetry.error_code = error_code
    else:
        if not isinstance(body, Mapping):
            raise _malformed("script_config", "GET")
        return body, "stored"
    try:
        result = await compatibility.ws_command({"type": "script/config", "entity_id": entity_id})
    except HomeAssistantApiError as exc:
        if exc.details.get("status") == 404:
            raise EntityNotFoundError(details=exc.details) from None
        raise
    config = result.get("config") if isinstance(result, Mapping) else None
    if not isinstance(config, Mapping):
        raise _malformed("script_config_loaded", "WEBSOCKET")
    return config, "loaded"


async def get_script_config(
    script_id: Annotated[str, Field(min_length=1, max_length=MAX_SCRIPT_ID_CHARS)],
) -> str:
    """Full YAML-equivalent config (sequence, fields, mode) of a script, by
    its key or its entity_id (script.<key>). Read-only.

    Reads the stored config under the script's storage key: the unique_id of
    the script's entity registry row, so a renamed script still reads, or the
    key passed when the row cannot be read. When nothing is stored under it
    (a YAML script), the config Home Assistant has loaded is returned; a
    script in neither place is entity_not_found. data is the config as Home
    Assistant holds it, with nothing added. metadata.config_source says which
    was returned: 'stored' or 'loaded'. metadata.script_id is the key read and
    metadata.entity_id the script's entity_id. metadata.config_hash is the
    16-character config hash of the stored config (null, with
    config_hash_unavailable_reason 'loaded_config', 'redacted' or
    'unhashable', when the loaded config was returned, when the reply redacts
    a value in it, or when it cannot be hashed). metadata.category is the
    script's category id. A config too large for the reply is cut, and
    data.response_completeness says what was left out. metadata.enrichment_notes names anything left out;
    when the registry read is not admitted, category is null with
    'enrichment_not_admitted' and the key passed is read. The basic REST and
    WebSocket read profiles that admit this tool do not attest the script
    config reads themselves. If the result contains 'use_blueprint', read the
    blueprint with get_blueprint before reasoning about behavior. Never runs,
    changes, reloads or deletes a script.
    """

    metadata: dict[str, Any] = {"provider": "engineering", "data_providers": list(DATA_PROVIDERS),
                                "fallback": "none", "fallback_occurred": False}
    read: dict[str, Any] = {}

    async def action():
        if not script_config_policy_allows_read():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        key = _script_key(script_id)
        entity_id = _PREFIX + key
        notes: list[str] = []
        key, category = await _resolve(entity_id, key, notes)
        metadata.update(script_id=key, entity_id=entity_id)
        body, source = await _read(key, entity_id)
        config_hash, reason = compatibility._automation_config_hash(body, source)
        metadata.update(config_source=source, config_hash=config_hash,
                        config_hash_unavailable_reason=reason, category=category,
                        enrichment_notes=notes)
        read["body"] = body
        return body

    reply = await run_structured(NAME, SUMMARY, action, metadata=metadata,
                                 response_limit=compatibility.SETTINGS.response_size_limit)
    if "body" not in read:
        return reply
    return await compatibility._bound_config(reply, read["body"], NAME, SUMMARY,
                                             {"script_id": metadata["script_id"]})


def _valid_arguments(arguments: Any) -> bool:
    if not isinstance(arguments, dict) or set(arguments) != {"script_id"}:
        return False
    try:
        _script_key(arguments["script_id"])
    except UnsafeRequestPathError:
        return False
    return True


class ScriptConfigTool(Tool):
    async def run(self, arguments, context=None, convert_result=False):
        if not _valid_arguments(arguments):
            # The refused value is never reflected.
            async def invalid():
                raise UnsafeRequestPathError("invalid_identifier", field="script_id")
            rendered = await run_structured(self.name, "", invalid,
                metadata={"provider": "none", "fallback_occurred": False},
                response_limit=compatibility.SETTINGS.response_size_limit)
            return self.fn_metadata.convert_result(rendered) if convert_result else rendered
        return await super().run(arguments, context, convert_result)


def registered_tool():
    tool = ScriptConfigTool.from_function(get_script_config, annotations=_READ_ANNOTATIONS)
    tool.parameters["additionalProperties"] = False
    return tool
