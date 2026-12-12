"""Public read-only state-run reduction (HAMCP-547).

The input boundary validates the raw arguments before SDK coercion and never
reflects a refused value. Each call builds one history reader over the
shared Core REST client and one statistics reader over the shared Core
WebSocket client, under this request's Core lease, so it sends only the
unchanged ``get_history_slices`` request or the ``get_statistics`` metadata
and hourly row commands. Nothing falls back to a delegated read.
"""

from __future__ import annotations

from typing import Annotated, Literal, NotRequired, TypedDict

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import ConfigDict, Field

from ..errors import ErrorCode, GovernanceError
from ..ha_core_readmission.runtime import CORE_READMISSION
from ..history_slices import native as history_native
from ..providers.routing import state_runs_policy_allows_read
from ..state_runs import contracts, service
from ..statistics_read import native as statistics_native
from ..tool_framework import run_structured
from .compatibility import REST_CLIENT, SETTINGS, WEBSOCKET_CLIENT

SUMMARY = "Returned state runs."

_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)
_PARTIAL = "State runs are partial: see partial_reasons."


class StateRunsMatch(TypedDict):
    """Exactly one of states, below or above."""

    __pydantic_config__ = ConfigDict(extra="forbid")

    states: NotRequired[Annotated[
        list[Annotated[str, Field(min_length=1, max_length=contracts.MAX_STATE_CHARS)]],
        Field(min_length=1, max_length=contracts.MAX_STATES),
    ]]
    below: NotRequired[float]
    above: NotRequired[float]


def _response_limit() -> int:
    return min(60_000, SETTINGS.response_size_limit)


def make_readers() -> tuple[history_native.NativeHistoryReader, service.StateRunsStatisticsReader]:
    secrets = statistics_native.known_secrets_for(SETTINGS)
    return (history_native.NativeHistoryReader(REST_CLIENT, known_secrets=secrets),
            service.StateRunsStatisticsReader(WEBSOCKET_CLIENT, CORE_READMISSION, known_secrets=secrets))


async def get_state_runs(
    entity_id: Annotated[str, Field(max_length=255)],
    start: Annotated[str, Field(max_length=64)],
    end: Annotated[str, Field(max_length=64)],
    match: StateRunsMatch,
    source: Literal[contracts.SOURCES] = "history",
    statistic: Literal[contracts.STATISTICS] | None = None,
    top: Annotated[int, Field(ge=1, le=contracts.MAX_TOP)] = contracts.DEFAULT_TOP,
) -> str:
    """Find the longest runs of one entity in a state, or below or above a number. Read-only.

    start and end are ISO 8601 with an offset (start inclusive, end
    exclusive). match holds exactly one of states (1 to 8 exact state
    strings), below or above (a number; compared strictly). source history
    (default) is exact, from recorded state changes, over at most 92 days;
    statistics uses the entity's hourly long-term statistics over at most
    416 days, comparing statistic (max, min, mean or change; default max for
    below, min for above). Returns the top runs (1 to 20, default 5) with
    start, end, seconds and whether each is open at the start or end
    (touching a gap or the covered span's edge, so its length is a lower
    bound), plus run_count, matched_seconds and the covered span. Evidence
    begins at the first recorded row: an earlier start is reported as
    no_history_before (see get_recorder_settings for retention). A call reads
    Home Assistant at most 24 times; when that ends the scan early the reply
    is partial (read_budget), a lower bound up to coverage.to, with no
    continuation: narrow the window or use source statistics. Never returns
    state values.
    """

    metadata = {"provider": "engineering", "data_providers": list(service.DATA_PROVIDERS),
                "fallback": "none", "fallback_occurred": False, "completeness": "failed"}
    warnings: list[str] = []

    async def action():
        if not state_runs_policy_allows_read():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        arguments = {"entity_id": entity_id, "start": start, "end": end, "match": match, "source": source,
                     "statistic": statistic, "top": top}
        request = contracts.validate_arguments({key: value for key, value in arguments.items()
                                                if value is not None})
        history_reader, statistics_reader = make_readers()
        reply = await service.read(request, history_reader=history_reader, statistics_reader=statistics_reader)
        metadata["completeness"] = reply["completeness"]
        if reply["partial"]:
            warnings.append(_PARTIAL)
        return reply

    return await run_structured(contracts.NAME, SUMMARY, action, warnings=warnings,
                                metadata=metadata, response_limit=_response_limit())


class StateRunsTool(Tool):
    async def run(self, arguments, context=None, convert_result=False):
        try:
            contracts.validate_arguments(arguments)
        except contracts.StateRunsError as error:
            # The refused value is never reflected; a long window states only
            # its source's limit, and an invalid argument only its closed
            # parameter name (HAMCP-707).
            refusal = error if error.reason == "window_too_large" else contracts.StateRunsError(
                "invalid_arguments", parameter=error.details.get("parameter"))

            async def invalid():
                raise refusal
            rendered = await run_structured(self.name, "", invalid,
                metadata={"provider": "none", "fallback_occurred": False},
                response_limit=_response_limit())
            return self.fn_metadata.convert_result(rendered) if convert_result else rendered
        # A null counts as absent, as the boundary read it, so the defaults apply.
        given = {key: value for key, value in arguments.items() if value is not None}
        if type(given.get("match")) is dict:
            given["match"] = {key: value for key, value in given["match"].items() if value is not None}
        return await super().run(given, context, convert_result)


def registered_tool():
    tool = StateRunsTool.from_function(get_state_runs, annotations=_READ_ANNOTATIONS)
    tool.parameters["additionalProperties"] = False
    return tool
