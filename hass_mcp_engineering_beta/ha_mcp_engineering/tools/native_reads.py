"""Public native read-only lists (HAMCP-591; scenes, HAMCP-445).

The input boundary validates the raw arguments before SDK coercion and never
reflects a refused value. Each report reuses native search's Core read
session factory (``tools.search.SEARCH``), configured at application start,
so it reads only the fixed ``search.core_contracts`` reads under this
request's Core lease. Nothing falls back to a delegated read.
"""

from __future__ import annotations

from typing import Annotated, Callable

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import Field

from .. import paging
from ..errors import ErrorCode, GovernanceError
from ..incident_logs.cursor import CursorCodec
from ..native_reads import contracts, service
from ..providers.routing import scene_list_policy_allows_read
from ..request_context import current_telemetry
from ..tool_framework import run_structured
from .compatibility import SETTINGS, ListCursor
from .search import SEARCH

SCENE_CURSORS = CursorCodec(contracts.SCENES.name)
DATA_PROVIDERS = ("direct_ha_api",)

_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)
_SCENES_PARTIAL = ("The scene list is partial: see partial_reasons and each scene's invalid_fields "
                   "and platform_status.")
_REDACTED = ("Engineering withheld credential-like text or shortened long strings; see "
             "redaction.")


def _response_limit() -> int:
    return min(60_000, SETTINGS.response_size_limit)


async def _run(contract: contracts.ListContract, summary: str, partial_warning: str,
               allows_read: Callable[[], bool], arguments: dict, report) -> str:
    metadata = {"provider": "engineering", "data_providers": list(DATA_PROVIDERS),
                "fallback": "none", "fallback_occurred": False, "completeness": "failed"}
    warnings: list[str] = []

    async def action():
        if not allows_read():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        request = contracts.validate_list_arguments(arguments)
        if SEARCH.session_factory is None:
            raise contracts.NativeReadError("authority_unavailable")
        reply = await report(
            request, session_factory=SEARCH.session_factory, known_secrets=SEARCH.known_secrets,
            budget=_response_limit() - paging.ENVELOPE_RESERVE_CHARS,
        )
        metadata["completeness"] = reply["completeness"]
        if reply["partial_reasons"]:
            warnings.append(partial_warning)
        if reply["redaction"]["redacted_field_count"] or reply["redaction"]["truncated_field_count"]:
            warnings.append(_REDACTED)
        telemetry = current_telemetry()
        if telemetry:
            telemetry.completeness = reply["completeness"]
            telemetry.result_status = "partial" if reply["partial_reasons"] else "success"
        return reply

    return await run_structured(contract.name, summary, action, warnings=warnings,
                                metadata=metadata, response_limit=_response_limit())


async def list_scenes(
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """List Home Assistant scenes. Read-only.

    Each scene's entity_id, name, icon, scene_id (the stored id of a UI
    scene; null for most integration scenes), platform (from the entity
    registry, with platform_status), member_count and entity_ids (its
    member entities, first 200, with entity_ids_truncated). A scene's body,
    its state (the time it was last activated) and its context are never
    returned. Pages in entity_id order: pass next_cursor back as cursor
    while has_more is true; a changed scene set refuses the cursor. An
    unreadable entity registry or an unexpected field makes the result
    partial with reasons. Never activates, creates, changes, reloads or
    deletes a scene.
    """

    return await _run(contracts.SCENES, "Returned scenes.", _SCENES_PARTIAL,
                      scene_list_policy_allows_read, {"limit": limit, "cursor": cursor},
                      lambda request, **kwargs: service.list_scenes(request, codec=SCENE_CURSORS, **kwargs))


class NativeListTool(Tool):
    async def run(self, arguments, context=None, convert_result=False):
        try:
            contracts.validate_list_arguments(arguments)
        except contracts.NativeReadError:
            # The refused value is never reflected.
            async def invalid():
                raise contracts.NativeReadError("invalid_arguments")
            rendered = await run_structured(self.name, "", invalid,
                metadata={"provider": "none", "fallback_occurred": False},
                response_limit=_response_limit())
            return self.fn_metadata.convert_result(rendered) if convert_result else rendered
        return await super().run(arguments, context, convert_result)


def _registered(function) -> Tool:
    tool = NativeListTool.from_function(function, annotations=_READ_ANNOTATIONS)
    tool.parameters["additionalProperties"] = False
    return tool


def registered_scenes_tool() -> Tool:
    return _registered(list_scenes)
