"""Public read-only recorder statistics (HAMCP-547).

The input boundary validates the raw arguments before SDK coercion and never
reflects a refused value. Each call builds one reader over the shared Core
WebSocket client, under this request's Core lease, so it sends only the three
fixed recorder reads of ``statistics_read.contracts.COMMANDS``. Nothing falls
back to a delegated read; the delegated ``ha_get_history`` stays.
"""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import Field

from .. import paging
from ..errors import ErrorCode, GovernanceError
from ..ha_core_readmission.runtime import CORE_READMISSION
from ..incident_logs.cursor import CursorCodec
from ..providers.routing import statistics_policy_allows_read
from ..statistics_read import contracts, native, service
from ..tool_framework import run_structured
from .compatibility import SETTINGS, WEBSOCKET_CLIENT, ListCursor

CURSORS = CursorCodec(contracts.NAME)
SUMMARY = "Returned recorder statistics."

_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)
_PARTIAL = "Statistics are partial: see partial_reasons."


def _response_limit() -> int:
    return min(60_000, SETTINGS.response_size_limit)


def make_reader() -> native.StatisticsReader:
    return native.StatisticsReader(WEBSOCKET_CLIENT, CORE_READMISSION,
                                   known_secrets=native.known_secrets_for(SETTINGS))


async def get_statistics(
    statistic_ids: Annotated[
        list[Annotated[str, Field(max_length=contracts.MAX_ID_CHARS)]],
        Field(min_length=1, max_length=contracts.MAX_IDS),
    ] | None = None,
    start: Annotated[str, Field(max_length=64)] | None = None,
    end: Annotated[str, Field(max_length=64)] | None = None,
    period: Literal[contracts.PERIODS] | None = None,
    types: Annotated[
        list[Literal[contracts.TYPES]], Field(min_length=1, max_length=len(contracts.TYPES)),
    ] | None = None,
    limit: Annotated[int, Field(ge=1, le=contracts.MAX_LIMIT)] = contracts.DEFAULT_LIMIT,
    cursor: ListCursor = "",
) -> str:
    """Read long-term recorder statistics (the Energy and statistics graphs' data). Read-only.

    With statistic_ids (1 to 8 ids, such as sensor.x or an external
    source:id), start, end (ISO 8601 with an offset; start inclusive,
    end exclusive) and period (5minute, hour, day, week, month or year), returns
    each id's series (name, display unit, statistics unit, mean type,
    has_sum, the types read and its row count) and rows of
    [series, start, ...columns] in each id's display unit. types selects
    from mean, min, max, sum, state and change (default: every type the id
    has). Day and longer periods follow Home Assistant's local calendar, so
    the first row may start before start. A call plans at most 10,000 rows
    over all ids; a longer window is refused with the ceiling. Without
    statistic_ids, lists the statistic ids the recorder holds. Pages of at
    most 1,000 rows: pass next_cursor back as cursor, with the same other
    arguments, while has_more is true; a changed row set refuses the
    cursor. Missing ids, types or rows make the result partial with
    reasons. For raw state changes use ha_get_history. Never changes,
    imports, clears or adjusts statistics.
    """

    metadata = {"provider": "engineering", "data_providers": list(service.DATA_PROVIDERS),
                "fallback": "none", "fallback_occurred": False, "completeness": "failed"}
    warnings: list[str] = []

    async def action():
        if not statistics_policy_allows_read():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        arguments = {"statistic_ids": statistic_ids, "start": start, "end": end, "period": period,
                     "types": types, "limit": limit, "cursor": cursor}
        request = contracts.validate_arguments({key: value for key, value in arguments.items()
                                                if value is not None})
        reply = await service.read(request, reader=make_reader(), codec=CURSORS,
                                   budget=_response_limit() - paging.ENVELOPE_RESERVE_CHARS)
        metadata["completeness"] = reply["completeness"]
        if reply["partial"]:
            warnings.append(_PARTIAL)
        return reply

    return await run_structured(contracts.NAME, SUMMARY, action, warnings=warnings,
                                metadata=metadata, response_limit=_response_limit())


class StatisticsTool(Tool):
    async def run(self, arguments, context=None, convert_result=False):
        try:
            contracts.validate_arguments(arguments)
        except contracts.StatisticsReadError as error:
            # The refused value is never reflected; a long window states only
            # the ceiling and its own planned rows.
            refusal = error if error.reason == "window_too_large" else contracts.StatisticsReadError(
                "invalid_arguments")

            async def invalid():
                raise refusal
            rendered = await run_structured(self.name, "", invalid,
                metadata={"provider": "none", "fallback_occurred": False},
                response_limit=_response_limit())
            return self.fn_metadata.convert_result(rendered) if convert_result else rendered
        # A null counts as absent, as the boundary read it, so the defaults apply.
        given = {key: value for key, value in arguments.items() if value is not None}
        return await super().run(given, context, convert_result)


def registered_tool():
    tool = StatisticsTool.from_function(get_statistics, annotations=_READ_ANNOTATIONS)
    tool.parameters["additionalProperties"] = False
    return tool
