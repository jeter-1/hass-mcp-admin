"""Fixed read contract for ``get_statistics`` (HAMCP-547).

Release 2.12.0 decision sheet item E1 (Josh, 2026-11-28, as relayed by the
architect): a native read of the recorder's long-term and short-term
statistics, beside the delegated ``ha_get_history``. Six periods, at most 8
ids, a 10,000-row ceiling over the whole window, pages of at most 1,000 rows
with the PC-1 cursor; without ids, the statistic id inventory, paged the same
way. No continuation token beyond PC-1, no signing, no write.

Three Core WebSocket commands are the whole command set (Home Assistant Core
2026.11.3, ``components/recorder/websocket_api.py``), each a single
``command()`` under ``SINGLE_READ``: one attempt and a 1 MiB reply bound.

- ``recorder/get_statistics_metadata`` with a NON-EMPTY ``statistic_ids``
  list. An empty list reads every id (``statistic_ids_set_or_none``), so the
  reader refuses one before dispatch.
- ``recorder/statistics_during_period`` for ONE id per command, with
  ``start_time``, ``end_time``, ``period`` and ``types``; never ``units``, so
  Core converts to the id's current display unit.
- ``recorder/list_statistic_ids`` without ``statistic_type``.

Which types an id has comes from ``mean_type`` and ``has_sum``
(``recorder/statistics.py:2028-2029``), never the legacy ``has_mean``:
``mean``, ``min`` and ``max`` when ``mean_type`` is not 0 (arithmetic or
circular), ``sum``, ``state`` and ``change`` when ``has_sum``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
import time
from types import MappingProxyType
from typing import Any

from ..errors import ErrorCode, GovernanceError
from ..incident_logs.contracts import MAX_FUTURE_SKEW_SECONDS, parse_timestamp_ms
from ..paging import MAX_CURSOR_CHARS


NAME = "get_statistics"
SCHEMA = "statistics-read-v1"
PROFILE = "statistics-read-v1"
NATIVE_VERSION = "core-ws-recorder-statistics-v1"
REVIEWED_VERSIONS = frozenset({NATIVE_VERSION})
# ``ha_core_readmission.routes.STATIC_TOOL_CORE_REQUIREMENTS["get_statistics"]``
# (a test pins the equality).
CORE_REQUIREMENTS = ("core.basic_websocket_read",)

METADATA_COMMAND = "recorder/get_statistics_metadata"
ROWS_COMMAND = "recorder/statistics_during_period"
INVENTORY_COMMAND = "recorder/list_statistic_ids"
COMMANDS = (METADATA_COMMAND, ROWS_COMMAND, INVENTORY_COMMAND)

PERIODS = ("5minute", "hour", "day", "week", "month", "year")
TYPES = ("mean", "min", "max", "sum", "state", "change")
MEAN_TYPES = MappingProxyType({0: "none", 1: "arithmetic", 2: "circular"})
MEAN_FAMILY = ("mean", "min", "max")
SUM_FAMILY = ("sum", "state", "change")

MAX_IDS = 8
# ids x the periods the window can hold, over the whole window.
MAX_ROWS = 10_000
# Rows one ``statistics_during_period`` command is planned to return.
MAX_ROWS_PER_COMMAND = 2_500
# The planner's own bound: 8 row commands (at most 8 ids, or fewer ids
# split in time) after the one metadata command.
MAX_ROW_COMMANDS = 8
MAX_COMMANDS = 1 + MAX_ROW_COMMANDS
DEFAULT_LIMIT = 500
MAX_LIMIT = 1_000
# Untrusted text (names, units, source, unit class) longer than this is
# shortened by the shared sanitizer.
MAX_TEXT = 255
MAX_ID_CHARS = 255

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
# 5minute and hour rows sit on the UTC grid of their own length.
STEP_MS = MappingProxyType({"5minute": 300_000, "hour": HOUR_MS})
# day and longer follow HA-local calendar boundaries: the shortest such
# period (a daylight-saving change removes at most one hour).
MIN_PERIOD_MS = MappingProxyType({
    "day": DAY_MS - HOUR_MS,
    "week": 7 * DAY_MS - HOUR_MS,
    "month": 28 * DAY_MS - HOUR_MS,
    "year": 365 * DAY_MS - HOUR_MS,
})

PARTIAL_REASONS = frozenset({
    "no_statistics_for_id",           # Core has no metadata for the id
    "type_not_available",             # a requested type the id does not have
    "no_rows_in_window",              # metadata, but no row in the window
    "rows_start_after_window_start",  # the first row starts after the first period
    "inventory_ids_withheld",         # inventory ids with an unusable id form
    "redacted_by_policy",             # the shared sanitizer withheld text
    "truncated_text",                 # the shared sanitizer shortened text
})
# The closed causes of ``statistics_unavailable``.
CAUSES = frozenset({
    "core_read_timeout", "core_read_failed", "core_read_unavailable", "representation_invalid",
    "provider_authority_changed", "sanitization_failed",
})
# The closed details of ``core_read_failed``.
FAILURE_DETAILS = frozenset({"response_too_large"})
READ_BUSY_SCOPES = frozenset({"caller", "global"})

ALLOWED_ARGUMENTS = frozenset({"statistic_ids", "start", "end", "period", "types", "limit", "cursor"})
ROWS_ARGUMENTS = frozenset({"statistic_ids", "start", "end", "period"})
_STATISTIC_ID = re.compile(r"[a-z0-9_]{1,64}[.:][a-z0-9_]{1,190}\Z")


class StatisticsReadError(GovernanceError):
    """Only a closed reason reaches error and audit serialization."""

    REASONS = frozenset({
        "invalid_arguments", "window_too_large", "authority_unavailable", "read_in_progress",
        "statistics_unavailable",
    })

    def __init__(self, reason: str, *, scope: str = "global", cause: str | None = None,
                 detail: str | None = None, planned_rows: int | None = None):
        if reason not in self.REASONS:
            reason, cause = "statistics_unavailable", None
        code = {
            "invalid_arguments": ErrorCode.INVALID_REQUEST,
            "window_too_large": ErrorCode.INVALID_REQUEST,
            "authority_unavailable": ErrorCode.PROVIDER_UNAVAILABLE,
        }.get(reason, ErrorCode.ANALYSIS_UNAVAILABLE)
        details: dict[str, Any] = {"reason": reason, "fallback_occurred": False}
        message = None
        if reason == "window_too_large":
            details["row_ceiling"] = MAX_ROWS
            if type(planned_rows) is int:
                details["planned_rows"] = planned_rows
        elif reason == "read_in_progress":
            # The shared read_busy code, as history slices (HAMCP-527).
            code = ErrorCode.READ_BUSY
            message = "Another long-window read is in progress; retry after it completes."
            details["scope"] = scope if scope in READ_BUSY_SCOPES else "global"
        elif reason == "statistics_unavailable":
            details["cause"] = cause if cause in CAUSES else "core_read_unavailable"
            if details["cause"] == "core_read_failed" and detail in FAILURE_DETAILS:
                details["detail"] = detail
        super().__init__(code, message, details=details)
        self.reason = reason
        self.cause = details.get("cause")


@dataclass(frozen=True, slots=True)
class StatisticsRequest:
    """``statistic_ids`` empty: the inventory mode."""

    statistic_ids: tuple[str, ...]
    start_ms: int | None
    end_ms: int | None
    period: str | None
    types: tuple[str, ...]  # canonical (TYPES) order
    types_explicit: bool
    limit: int
    cursor: str

    @property
    def inventory(self) -> bool:
        return not self.statistic_ids


def valid_statistic_id(value: Any) -> bool:
    return type(value) is str and len(value) <= MAX_ID_CHARS and _STATISTIC_ID.fullmatch(value) is not None


def available_types(mean_type: int, has_sum: bool) -> tuple[str, ...]:
    return tuple(name for name in TYPES
                 if (name in MEAN_FAMILY and mean_type != 0) or (name in SUM_FAMILY and has_sum))


def planned_rows(start_ms: int, end_ms: int, period: str) -> int:
    """The most rows one id can have in the half-open window."""

    if period in STEP_MS:
        step = STEP_MS[period]
        return -(-end_ms // step) - -(-start_ms // step)
    # Core widens the window outward to whole local periods: one more period
    # than the span holds at the shortest period length.
    return -(-(end_ms - start_ms) // MIN_PERIOD_MS[period]) + 1


def chunks(start_ms: int, end_ms: int, period: str) -> list[tuple[int, int]]:
    """Time-split command windows, each planned at MAX_ROWS_PER_COMMAND rows or fewer.

    ``5minute`` and ``hour`` chunks hold MAX_ROWS_PER_COMMAND grid points
    each, counted from the first grid point in the window. Longer periods
    use spans of one period fewer, since Core widens each command window to
    whole local periods; neighbouring commands then share their seam period,
    which the service de-duplicates.
    """

    if period in STEP_MS:
        step = STEP_MS[period]
        first = -(-start_ms // step) * step
        span = MAX_ROWS_PER_COMMAND * step
        windows, edge = [], start_ms
        point = first
        while point < end_ms:
            point += span
            stop = min(point, end_ms)
            windows.append((edge, stop))
            edge = stop
        return windows or [(start_ms, end_ms)]
    span = (MAX_ROWS_PER_COMMAND - 1) * MIN_PERIOD_MS[period]
    return [(edge, min(edge + span, end_ms)) for edge in range(start_ms, end_ms, span)]


def format_utc(value: int) -> str:
    """UTC ISO 8601 with ``Z``; milliseconds only when present."""

    seconds, millis = divmod(value, 1000)
    text = datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{text}.{millis:03d}Z" if millis else f"{text}Z"


def _instant(value: Any, *, round_up: bool = False) -> int:
    try:
        return parse_timestamp_ms(value, round_up=round_up)
    except ValueError:
        raise StatisticsReadError("invalid_arguments") from None


def validate_arguments(arguments: Any, *, now_ms: int | None = None) -> StatisticsRequest:
    """Validate raw caller arguments before the SDK can coerce them.

    ``None`` counts as absent. A refused value is never reflected: every
    refusal is the closed ``invalid_arguments`` reason, except a window that
    plans more than MAX_ROWS rows (``window_too_large``, with the ceiling and
    the planned rows).
    """

    if type(arguments) is not dict or not set(arguments) <= ALLOWED_ARGUMENTS:
        raise StatisticsReadError("invalid_arguments")
    given = {key: value for key, value in arguments.items() if value is not None}
    limit = given.get("limit", DEFAULT_LIMIT)
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise StatisticsReadError("invalid_arguments")
    cursor = given.get("cursor", "")
    if type(cursor) is not str or len(cursor) > MAX_CURSOR_CHARS:
        raise StatisticsReadError("invalid_arguments")
    if "statistic_ids" not in given:
        # The inventory takes only limit and cursor.
        if set(given) - {"limit", "cursor"}:
            raise StatisticsReadError("invalid_arguments")
        return StatisticsRequest((), None, None, None, (), False, limit, cursor)

    if not ROWS_ARGUMENTS <= set(given):
        raise StatisticsReadError("invalid_arguments")
    ids = given["statistic_ids"]
    if (type(ids) is not list or not 1 <= len(ids) <= MAX_IDS
            or not all(valid_statistic_id(item) for item in ids) or len(set(ids)) != len(ids)):
        raise StatisticsReadError("invalid_arguments")
    period = given["period"]
    if type(period) is not str or period not in PERIODS:
        raise StatisticsReadError("invalid_arguments")
    types = given.get("types")
    if types is None:
        selected, explicit = TYPES, False
    else:
        if (type(types) is not list or not 1 <= len(types) <= len(TYPES)
                or not all(type(item) is str and item in TYPES for item in types)
                or len(set(types)) != len(types)):
            raise StatisticsReadError("invalid_arguments")
        selected, explicit = tuple(name for name in TYPES if name in types), True
    start_ms, end_ms = _instant(given["start"]), _instant(given["end"], round_up=True)
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    if start_ms < 0 or end_ms <= start_ms or end_ms > now_ms + MAX_FUTURE_SKEW_SECONDS * 1000:
        raise StatisticsReadError("invalid_arguments")
    planned = len(ids) * planned_rows(start_ms, end_ms, period)
    if planned > MAX_ROWS:
        raise StatisticsReadError("window_too_large", planned_rows=planned)
    return StatisticsRequest(tuple(ids), start_ms, end_ms, period, selected, explicit, limit, cursor)


def finite_or_null(value: Any) -> bool:
    return value is None or (type(value) in (int, float) and math.isfinite(value))
