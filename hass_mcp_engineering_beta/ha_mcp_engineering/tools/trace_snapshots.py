"""HAMCP-225 automation trace snapshot tools.

Each response leaves through the service's one strict sanitized exit; the
tool adds only fixed warnings and metadata. Raw arguments are validated by
the closed contract before any coercion.
"""

from typing import Annotated, Any, Literal

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import Field, WithJsonSchema

from .. import trace_path_summary
from ..trace_snapshots import contracts as c
from ..trace_snapshots.runtime import TRACE_SNAPSHOTS
from ..tool_framework import run_structured
from .compatibility import SETTINGS


_PARTIAL_CAPTURE = ("Capture is partial: check each run's outcome and completeness, the selection "
                    "counts and the source listing.")
_PARTIAL_READ = ("Snapshot evidence is partial: values were redacted, truncated or withheld at capture "
                 "or on read, or a unit exceeded the page bound.")
_PARTIAL_LIST = "Some listed values were withheld by the strict read pass."


def _metadata(data_providers):
    return {"provider": "engineering", "data_providers": data_providers,
            "fallback_occurred": False, "upstream_calls": 0}


async def _respond(operation, summary, call, data_providers, partial_warning, *, notice=False):
    metadata = _metadata(data_providers)
    warnings = []

    async def action():
        value, partial = await call(TRACE_SNAPSHOTS.require())
        metadata["completeness"] = "partial" if partial else "complete"
        if partial:
            warnings.append(partial_warning)
        if notice:
            # HAMCP-610 (N1): the watch notice rides every trace-family reply.
            try:
                watch_notice = TRACE_SNAPSHOTS.trace_notice()
            except Exception:
                watch_notice = None
            if watch_notice is not None:
                metadata["watch_notice"] = watch_notice
        return value

    return await run_structured(operation, summary, action, warnings=warnings, metadata=metadata,
                                response_limit=min(60_000, SETTINGS.response_size_limit))


async def capture_automation_trace(
    automation_id: Annotated[str, Field(min_length=1, max_length=256)],
    run_id: Annotated[str, Field(max_length=128)] = "",
    include_condition_failures: Annotated[bool, Field(strict=True)] = False,
    note: Annotated[str, Field(max_length=c.NOTE_CHARS)] = "",
) -> str:
    """Store sanitized copies of an automation's retained Core traces before Core rotates them.

    Core keeps about five runs per automation. With run_id, exactly that run is
    captured; otherwise up to 5 retained runs, skipping not_triggered and
    (unless include_condition_failures) failed_conditions. A running run is not
    captured. Each run reports captured, already_captured, trace_not_retained,
    run_in_progress, over_size_bound, store_full or read_failed. Reads only
    trace/list and trace/get for the automation domain; writes only the
    Engineering-local store (500 snapshots and 128 MiB, 256 KiB each, 90 days;
    refused when full). Values are sanitized before storage; a resolved !secret in a field
    that is neither credential-named nor credential-shaped is not detectable.
    """
    return await _respond(
        "capture_automation_trace", "Captured automation trace snapshots.",
        lambda service: service.capture(automation_id=automation_id, run_id=run_id,
                                        include_condition_failures=include_condition_failures, note=note),
        ["direct_ha_api"], _PARTIAL_CAPTURE, notice=True)


async def list_trace_snapshots(
    automation_id: Annotated[str, Field(max_length=256)] = "",
    limit: Annotated[int, Field(strict=True, ge=1, le=c.LIST_LIMIT)] = 20,
    cursor: Annotated[str, Field(max_length=114)] = "",
    include_path: Annotated[bool, Field(strict=True)] = False,
) -> str:
    """List stored automation trace snapshots, newest first; no Home Assistant call.

    Shows store usage and each snapshot's origin (manual or trace_watch),
    completeness and expiry. include_path=true adds each row's path
    (script_execution, last_step and up to 10 branch choices), read from the
    stored record, to find one run among many; a page then holds at most 20
    rows and 40,000 bytes. watch_notice, present only while a watch is in
    its warning window or has lapsed in the last 7 days, names them (at most
    10) and how to renew. The cursor is bound to this caller and ends at a
    server restart.
    """
    return await _respond(
        "list_trace_snapshots", "Listed stored automation trace snapshots.",
        lambda service: service.list(automation_id=automation_id, limit=limit, cursor=cursor,
                                     include_path=include_path),
        [], _PARTIAL_LIST)


async def get_trace_snapshot(
    snapshot_id: Annotated[str, Field(min_length=32, max_length=32)],
    cursor: Annotated[str, Field(max_length=102)] = "",
    view: Annotated[Any, WithJsonSchema(
        {"type": "string", "enum": list(trace_path_summary.VIEWS), "default": "summary"}
    )] = trace_path_summary.DEFAULT_VIEW,
) -> str:
    """Read one stored automation trace snapshot in pages; no Home Assistant call.

    view="summary" (the default) returns the trigger, the branches taken and
    one bounded row per step, without variable values, service data or
    config; pass integrity.next_cursor until it is null. view="full" returns
    the stored trace: the first page carries the run summary, config,
    blueprint inputs and context; later pages carry steps in Core's path
    order; pass page.next_cursor. A cursor opens only the view that issued
    it. Every page is re-sanitized on read: a string partly redacted at
    capture is withheld whole. The cursor is bound to this caller and ends at
    a server restart.
    """
    return await _respond(
        "get_trace_snapshot", "Returned one stored automation trace snapshot page.",
        lambda service: service.get(snapshot_id=snapshot_id, cursor=cursor, view=view),
        [], _PARTIAL_READ, notice=True)


async def set_automation_trace_watch(
    action: Literal["add", "remove", "list", "renew", "clear"],
    automation_id: Annotated[str, Field(max_length=256)] = "",
    mode: Literal["failures", "executed"] = "failures",
    duration_hours: Annotated[int, Field(strict=True, ge=1, le=c.WATCH_MAX_HOURS)] = c.WATCH_DEFAULT_HOURS,
    priority: Literal["high", "normal"] | None = None,
    displace: Annotated[bool, Field(strict=True)] = False,
    include_lapsed: Annotated[bool, Field(strict=True)] = False,
    include_condition_failures: Annotated[bool, Field(strict=True)] = False,
    drop_snapshots: Annotated[bool, Field(strict=True)] = False,
    path_filter: list[str] | None = None,
    filter_failures: Annotated[bool, Field(strict=True)] = False,
    older_than_hours: Annotated[int, Field(strict=True, ge=1, le=c.WATCH_MAX_HOURS)] | None = None,
) -> str:
    """Add, remove, renew, clear or list watched automations whose new runs are captured automatically.

    Read-only toward Home Assistant, so no change plan or approval; every
    change is audited with the caller and every response returns the current
    watch list, a lifecycle summary and the lapsed watches (expired, ended or
    displaced in the last 7 days, at most 20). At most 20 watches, each
    lasting duration_hours (default 168, at most 2,160); a watch is
    expiring_soon when its time left is within its warning window: a tenth
    of its term, kept between 48 h and 168 h and at most half the term. The
    list action adds watch_notice while a watch is expiring or lapsed; a
    watch entering its window is audited once per term. add on a watched automation replaces
    its mode and expiry (and priority when given; new watches are normal).
    add at the limit is refused, unless displace is true: then the normal
    watch that expires soonest is ended and recorded as displaced; a high
    watch is never displaced. renew extends a watch (automation_id "" renews
    every watch) to at least now + duration_hours, never shortening it; a
    named lapsed watch is reinstated with its watch_id, mode and priority and
    a fresh baseline, and include_lapsed (only with "") reinstates lapsed
    watches newest first while slots are free. Every 30 s Engineering lists
    each watched automation's traces (high priority first) and captures new
    stopped runs matching the mode (failures: error, aborted, cancelled,
    failed_single, failed_max_runs, disallowed_recursion_detected or an error
    field; executed: every run except failed_conditions and not_triggered).
    A watch skipped while Core authority was unavailable or retired is
    polled in one catch-up poll as soon as authority returns, before the
    other watches (high before normal within each group).
    include_condition_failures (add only, refused on another action; default
    false; a replacing add sets it again) also captures failed_conditions
    runs in either mode; such a run without an error field whose path the
    watch already holds is not stored and evicts nothing
    (duplicate_condition_blocked_count, runtime only).
    Each watch keeps at most 20 snapshots; past that it evicts its own, one
    at a time: an unreadable record first, then the oldest snapshot whose
    path (outcome, last step and branches) is held more than once, then in
    executed mode the oldest non-failure, else the oldest. A failure is a
    failure stop or an error field. In executed mode a run that is not a
    failure never evicts a distinct failure: when only distinct failures are
    left it is not captured (failures_protected, counted in uncaptured_runs).
    A failed_conditions run without an error field that only the flag
    captures follows the executed order in either mode, so in failures mode
    too it never evicts a distinct failure.
    ring_size is the trace ring the newest fetched run's config states
    (ring_size_source trace_config), or 5 assumed (assumed_default) before
    the first fetched run. counter_scopes says what each count covers. Watch snapshots
    together never exceed 400 (100 MiB), and manual snapshots are never
    evicted. Polling pauses while Core authority is unavailable; missed runs
    are counted, never backfilled. Engineering polls over one held Core
    connection, authorized again before every command and closed after
    600 s, on an authority change or error, and when no watch is active.
    skipped_polls is stored: the polls of the watch that did not finish (not
    listed, or matching runs left for a later poll) since it was created or
    reinstated. Runtime only, never stored and reset on restart:
    recent_skipped_polls and recent_skip_reasons (core_authority_unavailable,
    core_authority_retired, tick_time_exhausted, trace_list_failed,
    trace_read_deferred) over the last hour, last_skipped_at and
    last_skip_reason, and recent_evicted_count over the last hour, with
    churning true at 20 or more (server health names churning watches).
    oldest_held_at is the capture time of the watch's oldest held snapshot.
    recent_protected_count counts runs refused as failures_protected in the
    last hour (runtime only). A watch at its quota is stuck (health names
    stuck watches) when it has any, or when its held snapshots, read from the
    store, leave nothing its next new non-failure run could replace, so it
    stays stuck after a restart; stuck_basis says which (observed_refusal or
    quota_full_unevictable). A stuck watch's snapshots stay until the 90-day
    retention unless a new failure replaces one. drop_snapshots (remove only, refused
    on another action; default false) also deletes that watch's own held
    snapshots from Engineering's store; manual snapshots, other watches'
    snapshots and Home Assistant data are never touched. The audit row lists
    the deleted snapshot IDs and the reply gives dropped_snapshot_count.
    Without it remove keeps them until retention. A lapsed watch's snapshots
    are dropped by renewing it and then removing it with drop_snapshots.
    clear deletes the watch's own held snapshots (automation_id required;
    older_than_hours, clear only, 1 to 2,160, keeps those captured within
    that many hours), oldest first and at most 20 per call; the watch, its
    counters, priority, filter and seen runs are kept, so cleared runs are
    not captured again. The audit row lists the deleted snapshot IDs and the
    reply gives cleared_snapshot_count. path_filter (add only; 1 to 4 step
    paths as Core trace keys, such as "action/1/choose/0", "action/2/else"
    or "trigger/1"; a replacing add sets or clears it) captures only runs
    that reached a step at or under one of the paths, by whole segments.
    Only reached steps match: a condition a run evaluated is not a step it
    reached, so a run that tested a choose option or an if and did not take
    it, or a repeat whose body never ran, does not match that branch, and a
    path into a condition is refused.
    A taken branch with an empty sequence leaves no step to match. A failure
    (a failure stop, an error field or a failed_conditions run) is captured
    whatever the filter unless filter_failures (add only, needs path_filter)
    is true. A filtered run is read, counted in filtered_out_count over the
    last hour (runtime only) and never read again; it is never stored, and
    it uses one of the 5 reads a watch makes per poll.
    """
    return await _respond(
        "set_automation_trace_watch", "Returned the automation trace watch list.",
        lambda service: service.watch(action=action, automation_id=automation_id, mode=mode,
                                      duration_hours=duration_hours, priority=priority,
                                      displace=displace, include_lapsed=include_lapsed,
                                      include_condition_failures=include_condition_failures,
                                      drop_snapshots=drop_snapshots, path_filter=path_filter,
                                      filter_failures=filter_failures,
                                      older_than_hours=older_than_hours),
        [], _PARTIAL_LIST)


_VALIDATORS = {
    "capture_automation_trace": c.validate_capture,
    "list_trace_snapshots": c.validate_list,
    "get_trace_snapshot": c.validate_get,
    "set_automation_trace_watch": c.validate_watch,
}


def validate_raw_arguments(tool_name, arguments):
    """Closed raw-argument check shared by the transport and the tool."""

    _VALIDATORS[tool_name](arguments)


class TraceSnapshotTool(Tool):
    async def run(self, arguments, context=None, convert_result=False):
        try:
            validate_raw_arguments(self.name, arguments)
        except c.TraceSnapshotError:
            async def invalid():
                raise c.TraceSnapshotError("invalid_arguments")
            result = await run_structured(self.name, "", invalid,
                metadata={"provider": "none", "fallback_occurred": False},
                response_limit=SETTINGS.response_size_limit)
            return self.fn_metadata.convert_result(result) if convert_result else result
        return await super().run(arguments, context, convert_result)


def _tool(function, *, read_only):
    tool = TraceSnapshotTool.from_function(function, annotations=ToolAnnotations(
        readOnlyHint=read_only, destructiveHint=False, idempotentHint=read_only, openWorldHint=False))
    tool.parameters["additionalProperties"] = False
    return tool


def registered_tools():
    return {
        "capture_automation_trace": _tool(capture_automation_trace, read_only=False),
        "list_trace_snapshots": _tool(list_trace_snapshots, read_only=True),
        "get_trace_snapshot": _tool(get_trace_snapshot, read_only=True),
        "set_automation_trace_watch": _tool(set_automation_trace_watch, read_only=False),
    }
