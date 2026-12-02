"""The longest runs of one entity in a state, reduced on the server (HAMCP-547).

``history`` scans slices ``[a, b)``, each the unchanged HAMCP-511 request
from ``a - 1 ms`` (Core leaves a row stamped exactly at the requested start
out of both the start state and the changes, so the overlap keeps it). A
later slice moves that start back, a microsecond at a time, off any row the
previous slice saw, since Core also collapses the later rows against the
older state it reports there. The first slice has no previous slice, so a
row stamped exactly at the window start - 1 ms would be hidden (HAMCP-576):
before it, one read of ``[start, start + 1 us)`` takes the state Core
reports at the window start itself (the HAMCP-565 detector). When the first
slice's state before the start differs, the first slice is read once more
from 1 us earlier; a second difference fails the call
(``core_read_unavailable``). The state in force at ``a`` is the last row at
or before ``a``; the changes are the rows after ``a``. A slice starts at 7 days. Only the bare single-read
refusal (``native.SLICE_REFUSED``: an oversize body, and also a disconnect,
a redirect or a Unicode error, which the transport reports the same way)
halves it, down to 1 hour, and only after the lease and the route
generation are rechecked unchanged; a slice of 1 hour or less that is still
refused fails the call. Every other failure fails the call, and the
detector read is never halved. Every request, the detector read included,
counts toward the 24 reads; when they run out first, the reply is a partial
lower bound up to ``coverage.to`` and the run at that seam is
``open_at_end`` (decision D4: no continuation).

``statistics`` reads the entity's metadata, then its hourly rows of one
statistic over at most four row commands. Each grid hour ``p`` with
``start <= p < end`` is one segment ``[p, min(p + 1 h, end))``; a missing or
null row is a gap.

Evidence begins at the first row: an earlier start is never assumed to be
any state. A gap ends a run; a run that touches a gap or a coverage edge is
open there, so its length is a lower bound. ``unavailable`` and ``unknown``
are ordinary states. States never leave the server: the reply holds times,
durations and counts, plus the statistics display unit, which passes the
shared sanitizer. The whole reply is sanitized once more on exit, and a
redaction there fails closed.

Reads are admitted through ``statistics_read.service.READ_SLOTS``, shared
with ``get_statistics`` and separate from the history slices' own (F13).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any

from ..history_slices import native as history_native
from ..history_slices.contracts import OVERLAP_US, HistorySlicesError, format_us
from ..history_slices.service import ReadSlots
from ..request_context import current_caller_id, current_telemetry
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from ..statistics_read import contracts as statistics_contracts
from ..statistics_read import native as statistics_native
from ..statistics_read.service import READ_SLOTS
from . import contracts as c


DATA_PROVIDERS = ("direct_ha_api",)
HISTORY_REVIEWED_VERSIONS = frozenset({history_native.VERSION})
STATISTICS_REVIEWED_VERSIONS = statistics_contracts.REVIEWED_VERSIONS
# A history state is a number only in this plain decimal form.
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\Z")
_BUDGET_HINT = "a lower bound up to coverage.to; narrow the window or use source statistics"
_RETENTION_HINT = "see get_recorder_settings"


class StateRunsStatisticsReader(statistics_native.StatisticsReader):
    """The ``get_statistics`` reader under this tool's authority (both Core requirements)."""

    requirements = c.CORE_REQUIREMENTS


@dataclass(slots=True)
class _Scan:
    """Contiguous ``(t0_us, t1_us, matched)`` segments; ``matched`` is ``None`` in a gap."""

    segments: list
    reasons: list
    coverage_from: int | None
    coverage_to: int | None
    rows: int
    missing_rows: int | None = None
    unit: str | None = None


def _fail(cause: str, detail: str | None = None) -> c.StateRunsError:
    return c.StateRunsError("state_runs_unavailable", cause=cause, detail=detail)


def _mapped(error: statistics_contracts.StatisticsReadError) -> c.StateRunsError:
    if error.reason == "authority_unavailable":
        return c.StateRunsError("authority_unavailable")
    if error.reason == "statistics_unavailable":
        return _fail(error.cause, (error.details or {}).get("detail"))
    return _fail("core_read_unavailable")


def matcher(request: c.StateRunsRequest):
    """``value -> bool``: a state string (history) or a float (statistics)."""

    if request.states is not None:
        states = frozenset(request.states)
        return lambda value: value in states

    if request.below is not None:
        below = request.below
        return lambda value: (number := _number(value)) is not None and number < below
    above = request.above
    return lambda value: (number := _number(value)) is not None and number > above


def _number(value: Any) -> float | None:
    """A finite number, or ``None``: a history state that is not plain decimal never matches."""

    if type(value) is str:
        if _NUMBER.match(value) is None:
            return None
        value = float(value)
    elif type(value) is int:
        value = float(value)
    return value if type(value) is float and math.isfinite(value) else None


def reduce_runs(segments: list, top: int) -> tuple[list[dict], int, int]:
    """``(longest, run_count, matched_us)`` over contiguous segments.

    A run is a maximal stretch of contiguous matched segments. It is open at
    its start when it begins at the first segment or right after a gap, and
    open at its end when it ends at the last segment or right before one.
    """

    runs: list[list] = []
    current: list | None = None
    edge = True  # the next segment follows a gap or the coverage start
    matched_us = 0
    for t0, t1, matched in segments:
        if matched is True:
            matched_us += t1 - t0
            if current is None:
                current = [t0, t1, edge, False]
                runs.append(current)
            else:
                current[1] = t1
        elif current is not None:
            current[3] = matched is None
            current = None
        edge = matched is None
    if current is not None:
        current[3] = True
    ordered = sorted(runs, key=lambda run: (-(run[1] - run[0]), run[0]))[:top]
    longest = [{"start": c.format_utc(t0), "end": c.format_utc(t1), "seconds": (t1 - t0) // c.SECOND_US,
                "open_at_start": open_start, "open_at_end": open_end}
               for t0, t1, open_start, open_end in ordered]
    return longest, len(runs), matched_us


class _History:
    """The sliced history scan."""

    def __init__(self, request: c.StateRunsRequest, reader: Any, authority: Any):
        self.request = request
        self.reader = reader
        self.authority = authority
        self.reads = 0

    def _recheck(self) -> None:
        try:
            self.authority._recheck()
        except statistics_contracts.StatisticsReadError:
            raise _fail("provider_authority_changed") from None
        if not self.reader.current():
            raise _fail("provider_authority_changed")

    async def _slice(self, low: int, high: int, start: int):
        """Rows for ``[low, high)``, read from ``start``, or ``None`` when the read budget is spent."""

        size = high - low
        while True:
            if self.reads >= c.MAX_READS:
                return None, high
            self._recheck()
            self.reads += 1
            rows = await self.reader.read_slice(self.request.entity_id, format_us(start), format_us(high))
            if rows == history_native.SLICE_REFUSED:
                # F2 (b): halve only on the bare refusal, with the lease and
                # route generation unchanged.
                self._recheck()
                if size <= c.MIN_SLICE_US:
                    raise _fail("core_read_unavailable")
                size = max(c.MIN_SLICE_US, size // 2)
                high = low + size
                continue
            if type(rows) is str:
                raise _fail(rows if rows in c.CAUSES else "core_read_unavailable")
            self._recheck()
            return rows, high

    async def _detect(self, low: int) -> tuple[str | None]:
        """The state Core reports at ``low`` itself: one read of ``[low, low + 1 us)`` (HAMCP-576).

        The HAMCP-565 detector. Core reports the state in force at a
        requested start as of that start, so this is the window start state
        even when the first slice, read from ``low - 1 ms``, hides a row
        stamped exactly there. It is never halved: the bare refusal fails
        the call like every other failure.
        """

        self._recheck()
        self.reads += 1
        rows = await self.reader.read_slice(self.request.entity_id, format_us(low), format_us(low + 1))
        if rows == history_native.SLICE_REFUSED:
            # As for a slice: a refusal with the lease or the route
            # generation changed is that change, not an unreadable body.
            self._recheck()
        if type(rows) is str:
            raise _fail(rows if rows in c.CAUSES else "core_read_unavailable")
        # Rows carry whole microseconds, so the read holds at most the state
        # in force at low, reported at low itself.
        if len(rows) > 1 or any(ts != low for ts, _ in rows):
            raise _fail("representation_invalid")
        self._recheck()
        return (rows[0][1] if rows else None,)

    async def scan(self) -> _Scan:
        request = self.request
        match = matcher(request)
        segments: list = []
        started = False
        gaps = rows = 0
        low, size = request.start_us, c.FIRST_SLICE_US
        budget_spent = False
        seen: set = set()  # the row times of the previous slice
        detected = await self._detect(low)
        reread = False
        while low < request.end_us:
            # Core leaves a row stamped exactly at the requested start out of
            # both the start state and the changes, and collapses the later
            # rows against the older state it reports there. The previous
            # slice saw every row before low, so a later slice is read from
            # the latest microsecond at or before low - 1 ms with no row.
            start = low - OVERLAP_US
            while start in seen:
                start -= 1
            got, high = await self._slice(low, min(low + size, request.end_us), start)
            if got is None:
                budget_spent = True
                break
            # A halved slice stays halved for the rest of the call.
            size = min(size, high - low)
            if detected is not None:
                # The first slice's state before low must be the detector's.
                # Different: a row is stamped exactly at low - 1 ms, hidden by
                # Core, so read the slice once more from 1 us earlier. Still
                # different: history changed between the reads, and the
                # state in force at the start is unknown.
                before = [state for ts, state in got if ts < low]
                if (before[-1] if before else None) != detected[0]:
                    if reread:
                        raise _fail("core_read_unavailable")
                    reread, seen = True, {start}
                    continue
                detected = None
            initial = [(ts, state) for ts, state in got if ts <= low]
            changes = [(ts, state) for ts, state in got if ts > low]
            # Each row once: a row before low belongs to the previous slice.
            rows += sum(1 for ts, _ in got if ts >= low)
            pieces: list = []
            cursor, state = low, None
            if initial:
                # Core stamps the state in force at the requested start; with
                # no row hidden there, the last row at or before low is exact.
                state = initial[-1][1]
                if not started and initial[-1][0] < low:
                    rows += 1
            for ts, value in changes:
                if ts > cursor:
                    pieces.append((cursor, ts, state))
                cursor, state = ts, value
            pieces.append((cursor, high, state))
            for t0, t1, value in pieces:
                if t0 >= t1:
                    continue
                if value is None:
                    if started:
                        if segments and segments[-1][2] is None:
                            segments[-1] = (segments[-1][0], t1, None)
                        else:
                            gaps += 1
                            segments.append((t0, t1, None))
                    continue
                started = True
                segments.append((t0, t1, match(value)))
            seen = {ts for ts, _ in got}
            low = high
        reasons: list[dict] = []
        # Segments run to the end of the last slice read: the window end, or
        # where the read budget ran out.
        coverage_from = segments[0][0] if segments else None
        coverage_to = segments[-1][1] if segments else None
        if coverage_from is None:
            reasons.append({"reason": "no_history_in_window"})
        elif coverage_from > request.start_us:
            reasons.append({"reason": "no_history_before", "before": c.format_utc(coverage_from),
                            "hint": _RETENTION_HINT})
        if gaps:
            reasons.append({"reason": "history_gap", "count": gaps})
        if budget_spent:
            reasons.append({"reason": "read_budget", "hint": _BUDGET_HINT})
        return _Scan(segments, reasons, coverage_from, coverage_to, rows)


class _Statistics:
    """The hourly statistics scan."""

    def __init__(self, request: c.StateRunsRequest, reader: Any):
        self.request = request
        self.reader = reader

    async def scan(self) -> _Scan:
        request = self.request
        statistic = request.statistic
        start_ms, end_ms = request.start_us // 1000, request.end_us // 1000
        found = await self.reader.metadata((request.entity_id,))
        entry = found.get(request.entity_id)
        if entry is None:
            return _Scan([], [{"reason": "no_statistics_for_id"}], None, None, 0, 0)
        unit = entry["display_unit_of_measurement"]
        if statistic not in statistics_contracts.available_types(entry["mean_type"], entry["has_sum"]):
            return _Scan([], [{"reason": "type_not_available", "statistic": statistic}], None, None, 0, 0, unit)
        hour = statistics_contracts.HOUR_MS
        first = -(-start_ms // hour) * hour
        grid = range(first, end_ms, hour)
        if not grid:
            # No hour starts in [start, end): nothing to read, and no answer.
            return _Scan([], [{"reason": "no_hour_in_window"}], None, None, 0, 0, unit)
        values: dict[int, Any] = {}
        for low, high in statistics_contracts.chunks(start_ms, end_ms, "hour"):
            for row_start, _, (value,) in await self.reader.rows(request.entity_id, low, high, "hour",
                                                                  (statistic,)):
                if row_start in values:
                    raise _fail("representation_invalid")
                values[row_start] = value
        if any(point not in grid for point in values):
            raise _fail("representation_invalid")
        match = matcher(request)
        segments: list = []
        present = 0
        for point in grid:
            value = values.get(point)
            t0, t1 = point * 1000, min(point + hour, end_ms) * 1000
            if value is None:
                segments.append((t0, t1, None))
            else:
                present += 1
                segments.append((t0, t1, match(value)))
        missing = len(grid) - present
        reasons = [{"reason": "missing_rows", "count": missing}] if missing else []
        coverage_from = segments[0][0] if segments else None
        coverage_to = segments[-1][1] if segments else None
        return _Scan(segments, reasons, coverage_from, coverage_to, present, missing, unit)


def _sanitize_unit(unit: Any, known_secrets: tuple[str, ...], registry: ReferenceMarkerRegistry,
                   reasons: list[dict]) -> str | None:
    if unit is None:
        return None
    result = sanitize_untrusted_data({"unit": unit}, known_secrets=known_secrets,
                                     max_string=statistics_contracts.MAX_TEXT, registry=registry)
    if result.failed_closed or type(result.value) is not dict or type(result.value.get("unit")) is not str:
        raise _fail("sanitization_failed")
    if result.redacted_field_count:
        reasons.append({"reason": "redacted_by_policy"})
    if result.truncated_field_count:
        reasons.append({"reason": "truncated_text"})
    return result.value["unit"]


def _finish(reply: dict, known_secrets: tuple[str, ...], registry: ReferenceMarkerRegistry) -> dict:
    """The exit pass: any new redaction or truncation fails closed."""

    result = sanitize_untrusted_data(reply, known_secrets=known_secrets, registry=registry)
    if result.failed_closed or result.redacted_field_count or result.truncated_field_count:
        raise _fail("sanitization_failed")
    return result.value


def _reply(request: c.StateRunsRequest, scan: _Scan, unit: str | None, core_reads: int) -> dict:
    longest, run_count, matched_us = reduce_runs(scan.segments, request.top)
    covered_us = sum(t1 - t0 for t0, t1, matched in scan.segments if matched is not None)
    coverage: dict[str, Any] = {
        "from": None if scan.coverage_from is None else c.format_utc(scan.coverage_from),
        "to": None if scan.coverage_to is None else c.format_utc(scan.coverage_to),
        "seconds": covered_us // c.SECOND_US,
        "rows": scan.rows,
    }
    if request.source == "statistics":
        coverage["missing_rows"] = scan.missing_rows
    return {
        "schema": c.SCHEMA,
        "entity_id": request.entity_id,
        "window": {"start": c.format_utc(request.start_us), "end": c.format_utc(request.end_us),
                   "end_exclusive": True},
        "source": request.source,
        "statistic": request.statistic,
        "resolution_seconds": 3600 if request.source == "statistics" else 0,
        "unit": unit,
        "coverage": coverage,
        "longest": longest,
        "run_count": run_count,
        "matched_seconds": matched_us // c.SECOND_US,
        "partial": bool(scan.reasons),
        "partial_reasons": scan.reasons,
        "completeness": "partial" if scan.reasons else "complete",
        "bounds": {"core_reads": core_reads, "read_budget": c.MAX_READS},
        "provider": "engineering",
        "data_providers": list(DATA_PROVIDERS),
        "fallback": "none",
    }


async def read(request: c.StateRunsRequest, *, history_reader: Any, statistics_reader: Any,
               slots: ReadSlots = READ_SLOTS) -> dict:
    """The reduced runs, or a closed ``StateRunsError``.

    ``statistics_reader`` carries the call's Core authority for both
    sources; ``history_reader`` serves the history source only.
    """

    telemetry = current_telemetry()
    failure: str | None = None

    def core_reads() -> int:
        return getattr(history_reader, "core_reads", 0) + getattr(statistics_reader, "core_reads", 0)

    try:
        caller = current_caller_id()
        history = request.source == "history"
        if (caller == "anonymous" or statistics_reader is None
                or getattr(statistics_reader, "version", None) not in STATISTICS_REVIEWED_VERSIONS
                or getattr(statistics_reader, "requirements", None) != c.CORE_REQUIREMENTS
                or not statistics_reader.ready()
                or (history and (history_reader is None
                                 or getattr(history_reader, "version", None) not in HISTORY_REVIEWED_VERSIONS
                                 or not history_reader.ready()))):
            raise c.StateRunsError("authority_unavailable")
        try:
            async with slots.hold(caller):
                # A lease lost while waiting refuses before any Core read.
                if not statistics_reader.current():
                    raise c.StateRunsError("authority_unavailable")
                statistics_reader.open()
                if history:
                    scan = await _History(request, history_reader, statistics_reader).scan()
                else:
                    scan = await _Statistics(request, statistics_reader).scan()
                registry = ReferenceMarkerRegistry()
                secrets = statistics_reader.known_secrets
                unit = _sanitize_unit(scan.unit, secrets, registry, scan.reasons) if not history else None
                reply = _finish(_reply(request, scan, unit, core_reads()), secrets, registry)
        except HistorySlicesError as error:
            # Only the slots raise it: the shared read_busy refusal.
            raise c.StateRunsError("read_in_progress", scope=error.details.get("scope")) from None
        except statistics_contracts.StatisticsReadError as error:
            raise _mapped(error) from None
    except c.StateRunsError as error:
        failure = error.cause or error.reason
        raise
    except BaseException:
        failure = "internal_error"
        raise
    finally:
        if telemetry is not None:
            telemetry.audit_context.update(
                provider="engineering", data_providers=list(DATA_PROVIDERS), fallback="none",
                operation=c.NAME, upstream_calls=core_reads(), failure=failure,
            )
    if telemetry is not None:
        telemetry.completeness = reply["completeness"]
        telemetry.result_status = "partial" if reply["partial"] else "success"
    return reply
