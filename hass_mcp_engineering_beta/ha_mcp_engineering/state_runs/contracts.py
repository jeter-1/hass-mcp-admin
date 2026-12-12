"""Fixed read contract for ``get_state_runs`` (HAMCP-547).

Release 2.12.0 decision sheet items E1 and D4 (Josh, 2026-11-28, as relayed
by the architect): the longest runs of one entity in a state, or below or
above a threshold, reduced on the server over a bounded window.

- ``history`` (default, exact): the reviewed HAMCP-511 Core history request,
  unchanged, through ``NativeHistoryReader.read_slice``; slices of 7 days
  that halve on the bare single-read refusal down to 1 hour; at most 24
  Core reads and 92 days a call. ``HistorySliceService`` is never entered,
  so ``get_history_slices`` keeps its own 7-day and 12-read refusals.
- ``statistics`` (numeric, hourly): the ``get_statistics`` reader at
  ``hour``; at most 416 days (the 10,000-row ceiling).

A scan that runs out of reads first returns a partial answer marked as a
lower bound (``read_budget``); there is no continuation token (D4).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import time
from typing import Any

from ..errors import ErrorCode, GovernanceError
from ..history_slices.contracts import valid_entity_id
from ..incident_logs.contracts import MAX_FUTURE_SKEW_SECONDS, parse_timestamp_ms


NAME = "get_state_runs"
SCHEMA = "state-runs-v1"
# ``ha_core_readmission.routes.STATIC_TOOL_CORE_REQUIREMENTS["get_state_runs"]``
# (a test pins the equality): the history request and the statistics reads.
CORE_REQUIREMENTS = ("core.basic_rest_read", "core.basic_websocket_read")

SOURCES = ("history", "statistics")
STATISTICS = ("max", "min", "mean", "change")
DEFAULT_STATISTIC = {"below": "max", "above": "min"}

SECOND_US = 1_000_000
HOUR_US = 3600 * SECOND_US
DAY_US = 24 * HOUR_US
MAX_HISTORY_DAYS = 92
# 416 days of hourly rows stay within get_statistics' 10,000-row ceiling.
MAX_STATISTICS_DAYS = 416
MAX_DAYS = {"history": MAX_HISTORY_DAYS, "statistics": MAX_STATISTICS_DAYS}
# Core reads one call may make (every history request, refused or not; every
# statistics command).
MAX_READS = 24
FIRST_SLICE_US = 7 * DAY_US
MIN_SLICE_US = HOUR_US
MAX_STATES = 8
MAX_STATE_CHARS = 255
MAX_THRESHOLD = 1e15
DEFAULT_TOP = 5
MAX_TOP = 20

PARTIAL_REASONS = frozenset({
    "no_history_before",        # the first history row is later than start
    "no_history_in_window",     # Core returned no history row for the window
    "history_gap",              # a slice returned no state in force at its start
    "read_budget",              # the reads ran out before end: a lower bound
    "no_statistics_for_id",     # Core has no statistics metadata for the entity
    "type_not_available",       # the entity's statistics lack the statistic
    "missing_rows",             # hourly rows absent or null: gaps
    "no_hour_in_window",        # no hour starts in the window: nothing read
    "redacted_by_policy",       # the shared sanitizer withheld the unit
    "truncated_text",           # the shared sanitizer shortened the unit
})
CAUSES = frozenset({
    "core_read_timeout", "core_read_failed", "core_read_unavailable", "representation_invalid",
    "provider_authority_changed", "sanitization_failed",
})
FAILURE_DETAILS = frozenset({"response_too_large"})
READ_BUSY_SCOPES = frozenset({"caller", "global"})

ALLOWED_ARGUMENTS = frozenset({"entity_id", "start", "end", "match", "source", "statistic", "top"})
REQUIRED_ARGUMENTS = frozenset({"entity_id", "start", "end", "match"})
MATCH_KEYS = frozenset({"states", "below", "above"})
# HAMCP-707: the closed names an invalid_arguments refusal may point to.
# "arguments" is the argument object itself; a caller's value never appears.
PARAMETERS = ALLOWED_ARGUMENTS | {"arguments"}


class StateRunsError(GovernanceError):
    """Only a closed reason reaches error and audit serialization."""

    REASONS = frozenset({
        "invalid_arguments", "window_too_large", "authority_unavailable", "read_in_progress",
        "state_runs_unavailable",
    })

    def __init__(self, reason: str, *, scope: str = "global", cause: str | None = None,
                 detail: str | None = None, source: str | None = None, parameter: str | None = None):
        if reason not in self.REASONS:
            reason, cause = "state_runs_unavailable", None
        code = {
            "invalid_arguments": ErrorCode.INVALID_REQUEST,
            "window_too_large": ErrorCode.INVALID_REQUEST,
            "authority_unavailable": ErrorCode.PROVIDER_UNAVAILABLE,
        }.get(reason, ErrorCode.ANALYSIS_UNAVAILABLE)
        details: dict[str, Any] = {"reason": reason, "fallback_occurred": False}
        message = None
        if reason == "invalid_arguments" and parameter in PARAMETERS:
            details["parameter"] = parameter
        elif reason == "window_too_large":
            details["max_days"] = MAX_DAYS.get(source, MAX_HISTORY_DAYS)
        elif reason == "read_in_progress":
            # The shared read_busy code, as history slices (HAMCP-527).
            code = ErrorCode.READ_BUSY
            message = "Another long-window read is in progress; retry after it completes."
            details["scope"] = scope if scope in READ_BUSY_SCOPES else "global"
        elif reason == "state_runs_unavailable":
            details["cause"] = cause if cause in CAUSES else "core_read_unavailable"
            if details["cause"] == "core_read_failed" and detail in FAILURE_DETAILS:
                details["detail"] = detail
        super().__init__(code, message, details=details)
        self.reason = reason
        self.cause = details.get("cause")


@dataclass(frozen=True, slots=True)
class StateRunsRequest:
    entity_id: str
    start_us: int
    end_us: int
    source: str
    states: tuple[str, ...] | None  # exactly one of states, below, above
    below: float | None
    above: float | None
    statistic: str | None  # statistics source only
    top: int


def _threshold(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > MAX_THRESHOLD:
        raise StateRunsError("invalid_arguments", parameter="match")
    return float(value)


def _instant_us(value: Any, parameter: str, *, round_up: bool = False) -> int:
    try:
        return parse_timestamp_ms(value, round_up=round_up) * 1000
    except ValueError:
        raise StateRunsError("invalid_arguments", parameter=parameter) from None


def validate_arguments(arguments: Any, *, now_ms: int | None = None) -> StateRunsRequest:
    """Validate raw caller arguments before the SDK can coerce them.

    ``None`` counts as absent. A refused value is never reflected: every
    refusal is the closed ``invalid_arguments`` reason, naming only the closed
    parameter it concerns (HAMCP-707), except a window longer than its source
    allows (``window_too_large``, with the limit).
    """

    if type(arguments) is not dict or not set(arguments) <= ALLOWED_ARGUMENTS:
        raise StateRunsError("invalid_arguments", parameter="arguments")
    given = {key: value for key, value in arguments.items() if value is not None}
    if not REQUIRED_ARGUMENTS <= set(given):
        raise StateRunsError("invalid_arguments", parameter=min(REQUIRED_ARGUMENTS - set(given)))
    entity_id = given["entity_id"]
    if not valid_entity_id(entity_id):
        raise StateRunsError("invalid_arguments", parameter="entity_id")
    source = given.get("source", "history")
    if type(source) is not str or source not in SOURCES:
        raise StateRunsError("invalid_arguments", parameter="source")
    top = given.get("top", DEFAULT_TOP)
    if type(top) is not int or not 1 <= top <= MAX_TOP:
        raise StateRunsError("invalid_arguments", parameter="top")

    match = given["match"]
    if type(match) is not dict or not set(match) <= MATCH_KEYS:
        raise StateRunsError("invalid_arguments", parameter="match")
    match = {key: value for key, value in match.items() if value is not None}
    if len(match) != 1:
        raise StateRunsError("invalid_arguments", parameter="match")
    [(kind, value)] = match.items()
    states = below = above = None
    if kind == "states":
        if (type(value) is not list or not 1 <= len(value) <= MAX_STATES
                or not all(type(item) is str and 1 <= len(item) <= MAX_STATE_CHARS for item in value)
                or len(set(value)) != len(value)):
            raise StateRunsError("invalid_arguments", parameter="match")
        states = tuple(value)
    elif kind == "below":
        below = _threshold(value)
    else:
        above = _threshold(value)

    statistic = given.get("statistic")
    if source == "history":
        if statistic is not None:
            raise StateRunsError("invalid_arguments", parameter="statistic")
    else:
        # Statistics are numbers: a state list cannot match them.
        if states is not None:
            raise StateRunsError("invalid_arguments", parameter="match")
        if statistic is None:
            statistic = DEFAULT_STATISTIC[kind]
        if type(statistic) is not str or statistic not in STATISTICS:
            raise StateRunsError("invalid_arguments", parameter="statistic")

    start_us, end_us = _instant_us(given["start"], "start"), _instant_us(given["end"], "end", round_up=True)
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    if start_us < 0:
        raise StateRunsError("invalid_arguments", parameter="start")
    # An end at or before the start, or past the allowed clock skew.
    if end_us <= start_us or end_us > (now_ms + MAX_FUTURE_SKEW_SECONDS * 1000) * 1000:
        raise StateRunsError("invalid_arguments", parameter="end")
    if end_us - start_us > MAX_DAYS[source] * DAY_US:
        raise StateRunsError("window_too_large", source=source)
    return StateRunsRequest(entity_id, start_us, end_us, source, states, below, above, statistic, top)


def format_utc(value_us: int) -> str:
    """UTC ISO 8601 with ``Z``; microseconds only when present."""

    moment = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value_us)
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    return f"{text}.{value_us % SECOND_US:06d}Z" if value_us % SECOND_US else f"{text}Z"
