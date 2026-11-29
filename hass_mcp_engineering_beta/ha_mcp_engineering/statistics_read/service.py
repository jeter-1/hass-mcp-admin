"""One page of recorder statistics, or the statistic id inventory (HAMCP-547).

Every page re-reads its sources (PC-1): the cursor is checked before any
read, and the set digest of the whole ordered row set after it. Rows mode
reads the requested ids' metadata in one command, then each id's rows in at
most ``contracts.MAX_ROW_COMMANDS`` commands in total, one id per command,
split in time; inventory mode is one command.

Kept rows follow the half-open window: a row is kept when it overlaps
``[start, end)`` (its start is before ``end`` and its end after ``start``).
Core widens day and longer commands outward to whole HA-local periods, so a
first row may start before ``start``, and the row that starts at ``end`` is
dropped. Neighbouring time-split commands share their seam period; it is
kept once. Each id's row count must stay within the planned bound, else the
read fails closed.

Reads are admitted through one ``ReadSlots`` (HAMCP-527 constants) shared
with ``get_state_runs`` and separate from the history slices' own: one read
runs per caller (three more may wait) and two run globally, so with the
history slices' two at most four long-window reads run at once. Untrusted Core text (names, units,
source, unit class, inventory ids) passes the shared sanitizer before it is
returned; ``_finish`` sanitizes the whole reply once more, and a redaction
there fails the read closed.
"""

from __future__ import annotations

import json
from typing import Any

from .. import paging
from ..errors import GovernanceError
from ..history_slices.contracts import HistorySlicesError
from ..history_slices.service import ReadSlots
from ..incident_logs.cursor import CursorCodec
from ..request_context import current_caller_id, current_telemetry
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from . import contracts as c


# get_statistics and get_state_runs (HAMCP-547 F13).
READ_SLOTS = ReadSlots()
DATA_PROVIDERS = ("direct_ha_api",)


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


def _invalid() -> c.StatisticsReadError:
    return c.StatisticsReadError("statistics_unavailable", cause="representation_invalid")


class _Cleaner:
    """The shared sanitizer over one request's untrusted text."""

    def __init__(self, known_secrets: tuple[str, ...]) -> None:
        self.known_secrets = tuple(known_secrets)
        self.registry = ReferenceMarkerRegistry()

    def __call__(self, value: dict) -> tuple[dict, int, int]:
        result = sanitize_untrusted_data(value, known_secrets=self.known_secrets, max_string=c.MAX_TEXT,
                                         registry=self.registry)
        if result.failed_closed or type(result.value) is not dict or set(result.value) != set(value):
            raise c.StatisticsReadError("statistics_unavailable", cause="sanitization_failed")
        return result.value, result.redacted_field_count, result.truncated_field_count

    def finish(self, reply: dict) -> dict:
        """The exit pass: any new redaction or truncation fails closed."""

        if type(reply.get("next_cursor")) is str:
            self.registry.register_output(reply["next_cursor"], self.known_secrets)
        result = sanitize_untrusted_data(reply, known_secrets=self.known_secrets, registry=self.registry)
        if result.failed_closed or result.redacted_field_count or result.truncated_field_count:
            raise c.StatisticsReadError("statistics_unavailable", cause="sanitization_failed")
        return result.value


def _text_reasons(redacted: int, truncated: int) -> list[dict]:
    reasons = []
    if redacted:
        reasons.append({"reason": "redacted_by_policy"})
    if truncated:
        reasons.append({"reason": "truncated_text"})
    return reasons


def _status(reasons: list[dict]) -> dict:
    return {"partial": bool(reasons), "partial_reasons": reasons,
            "completeness": "partial" if reasons else "complete"}


def query_fingerprint(codec: CursorCodec, request: c.StatisticsRequest) -> str:
    if request.inventory:
        return codec.fingerprint({"mode": "inventory"})
    return codec.fingerprint({
        "mode": "rows", "ids": list(request.statistic_ids), "start": request.start_ms, "end": request.end_ms,
        "period": request.period, "types": list(request.types),
    })


async def read(request: c.StatisticsRequest, *, reader: Any, codec: CursorCodec, budget: int,
               slots: ReadSlots = READ_SLOTS) -> dict:
    """One page, or a closed ``StatisticsReadError`` / cursor ``GovernanceError``.

    ``budget`` is the characters the whole reply may take.
    """

    telemetry = current_telemetry()
    failure: str | None = None
    try:
        caller = current_caller_id()
        # ready() commits no Core authority: it is committed after the read
        # slots are held, immediately before the first Core command.
        if (caller == "anonymous" or reader is None or getattr(reader, "version", None) not in c.REVIEWED_VERSIONS
                or not reader.ready()):
            raise c.StatisticsReadError("authority_unavailable")
        fingerprint = query_fingerprint(codec, request)
        position = paging.open_cursor(codec, request.cursor, fingerprint)
        try:
            async with slots.hold(caller):
                # A lease lost while waiting refuses before any Core command.
                if not reader.current():
                    raise c.StatisticsReadError("authority_unavailable")
                reader.open()
                if request.inventory:
                    reply = await _inventory(request, reader, codec, fingerprint, position, budget)
                else:
                    reply = await _rows(request, reader, codec, fingerprint, position, budget)
        except HistorySlicesError as error:
            # Only the slots raise it: the shared read_busy refusal.
            raise c.StatisticsReadError("read_in_progress", scope=error.details.get("scope")) from None
    except c.StatisticsReadError as error:
        failure = error.cause or error.reason
        raise
    except GovernanceError as error:
        failure = (error.details or {}).get("reason") or "refused"
        raise
    except BaseException:
        failure = "internal_error"
        raise
    finally:
        if telemetry is not None:
            telemetry.audit_context.update(
                provider="engineering", data_providers=list(DATA_PROVIDERS), fallback="none",
                operation=c.NAME, upstream_calls=getattr(reader, "core_reads", 0), failure=failure,
            )
    if telemetry is not None:
        telemetry.completeness = reply["completeness"]
        telemetry.result_status = "partial" if reply["partial"] else "success"
    return reply


async def _rows(request, reader, codec, fingerprint, position, budget) -> dict:
    start_ms, end_ms, period = request.start_ms, request.end_ms, request.period
    found = await reader.metadata(request.statistic_ids)
    reasons: list[dict] = []
    plans = []
    for statistic_id in request.statistic_ids:
        entry = found.get(statistic_id)
        if entry is None:
            reasons.append({"reason": "no_statistics_for_id", "statistic_id": statistic_id})
            continue
        have = c.available_types(entry["mean_type"], entry["has_sum"])
        selected = tuple(name for name in request.types if name in have)
        if request.types_explicit:
            reasons += [{"reason": "type_not_available", "statistic_id": statistic_id, "type": name}
                        for name in request.types if name not in have]
        plans.append((statistic_id, entry, selected))

    planned = c.planned_rows(start_ms, end_ms, period)
    windows = c.chunks(start_ms, end_ms, period)
    if len(windows) * sum(1 for plan in plans if plan[2]) > c.MAX_ROW_COMMANDS:
        # The planner's own bound; argument validation keeps every admitted
        # window inside it (a test enumerates the worst cases).
        raise c.StatisticsReadError("window_too_large", planned_rows=len(request.statistic_ids) * planned)

    series_rows: list[list[tuple[int, int, tuple]]] = []
    for statistic_id, entry, selected in plans:
        kept: list[tuple[int, int, tuple]] = []
        if selected:
            seen: dict[int, int] = {}
            collected: list[tuple[int, int, tuple]] = []
            for low, high in windows:
                got = await reader.rows(statistic_id, low, high, period, selected)
                if len(got) > c.planned_rows(low, high, period):
                    raise _invalid()
                for row in got:
                    if collected and row[0] <= collected[-1][0]:
                        # Only the shared seam period may repeat, with the same end; the first copy is kept.
                        if seen.get(row[0]) != row[1]:
                            raise _invalid()
                        continue
                    seen[row[0]] = row[1]
                    collected.append(row)
            kept = [row for row in collected if row[0] < end_ms and row[1] > start_ms]
            if len(kept) > planned:
                raise _invalid()
            step = c.STEP_MS.get(period)
            first_period = -(-start_ms // step) * step if step else start_ms
            if not kept:
                reasons.append({"reason": "no_rows_in_window", "statistic_id": statistic_id})
            elif kept[0][0] > first_period:
                reasons.append({"reason": "rows_start_after_window_start", "statistic_id": statistic_id})
        elif not request.types_explicit:
            reasons.append({"reason": "no_rows_in_window", "statistic_id": statistic_id})
        series_rows.append(kept)

    columns = [name for name in c.TYPES if any(name in plan[2] for plan in plans)]
    clean = _Cleaner(reader.known_secrets)
    series, redacted, truncated = [], 0, 0
    for (statistic_id, entry, selected), kept in zip(plans, series_rows):
        text, red, cut = clean({
            "statistic_id": statistic_id, "name": entry["name"], "unit": entry["display_unit_of_measurement"],
            "statistics_unit": entry["statistics_unit_of_measurement"], "unit_class": entry["unit_class"],
            "source": entry["source"],
        })
        redacted, truncated = redacted + red, truncated + cut
        series.append({
            **text, "mean_type": c.MEAN_TYPES[entry["mean_type"]], "has_sum": entry["has_sum"],
            "types": list(selected), "rows": len(kept),
            "first_start": c.format_utc(kept[0][0]) if kept else None,
            "last_start": c.format_utc(kept[-1][0]) if kept else None,
        })
    reasons += _text_reasons(redacted, truncated)

    identities, rows = [], []
    for index, ((statistic_id, _entry, selected), kept) in enumerate(zip(plans, series_rows)):
        for start, _end, values in kept:
            by_type = dict(zip(selected, values))
            identities.append(f"{statistic_id}@{start}")
            rows.append([index, c.format_utc(start), *(by_type.get(name) for name in columns)])
    digest = paging.set_digest(codec, identities)
    offset = position.require_set(codec, digest, len(rows))

    head = {
        "schema": c.SCHEMA, "mode": "rows",
        "window": {"start": c.format_utc(start_ms), "end": c.format_utc(end_ms), "period": period,
                   "end_exclusive": True},
        "series": series, "columns": ["series", "start", *columns],
    }
    tail = {
        **_status(reasons),
        "bounds": {"planned_rows": len(request.statistic_ids) * planned, "row_ceiling": c.MAX_ROWS,
                   "core_commands": reader.core_reads},
        "provider": "engineering", "data_providers": list(DATA_PROVIDERS), "fallback": "none",
    }
    return _page(clean, codec, head, tail, rows[offset: offset + request.limit], fingerprint, digest, offset,
                 len(rows), "rows", 1, budget)


async def _inventory(request, reader, codec, fingerprint, position, budget) -> dict:
    entries, withheld = await reader.inventory()
    clean = _Cleaner(reader.known_secrets)
    rows, tallies = [], {}
    for entry in entries:
        text, red, cut = clean({
            "statistic_id": entry["statistic_id"], "name": entry["name"], "source": entry["source"],
            "unit": entry["display_unit_of_measurement"],
            "statistics_unit": entry["statistics_unit_of_measurement"], "unit_class": entry["unit_class"],
        })
        if text["statistic_id"] != entry["statistic_id"]:
            # An id the sanitizer changed is counted, never shown.
            withheld += 1
            continue
        tallies[entry["statistic_id"]] = (red, cut)
        rows.append({**text, "mean_type": c.MEAN_TYPES[entry["mean_type"]], "has_sum": entry["has_sum"],
                     "types": list(c.available_types(entry["mean_type"], entry["has_sum"]))})
    rows.sort(key=lambda row: row["statistic_id"])
    digest = paging.set_digest(codec, [row["statistic_id"] for row in rows])
    offset = position.require_set(codec, digest, len(rows))
    window = rows[offset: offset + request.limit]

    def tail_for(shown) -> dict:
        # Redaction and truncation are reported for the rows the page shows.
        reasons = [{"reason": "inventory_ids_withheld", "count": withheld}] if withheld else []
        reasons += _text_reasons(sum(tallies[key][0] for key in shown), sum(tallies[key][1] for key in shown))
        return {**_status(reasons), "bounds": {"core_commands": reader.core_reads}, "provider": "engineering",
                "data_providers": list(DATA_PROVIDERS), "fallback": "none"}

    head = {"schema": c.SCHEMA, "mode": "inventory"}
    page = _fill(codec, head, tail_for([row["statistic_id"] for row in window]), window, fingerprint, digest,
                 offset, len(rows), "statistic_ids", "statistic_id", budget)
    reply = {**head, **page, **tail_for([row["statistic_id"] for row in page["statistic_ids"]])}
    if len(_compact(reply)) > budget:
        raise paging.page_exceeds_limit(codec.feature)
    return clean.finish(reply)


def _fill(codec, head, tail, window, fingerprint, digest, offset, total, row_key, identity, budget) -> dict:
    page = paging.fill_page(
        window, codec=codec, query=fingerprint, digest=digest, offset=offset, total=total, row_key=row_key,
        identity=identity, budget=budget - len(_compact({**head, **tail})),
        legacy_count=False, legacy_truncated=False,
    )
    if page.get("omitted_ids"):
        # A statistics row is never too large for a page of its own.
        raise paging.page_exceeds_limit(codec.feature)
    return page


def _page(clean, codec, head, tail, window, fingerprint, digest, offset, total, row_key, identity,
          budget) -> dict:
    page = _fill(codec, head, tail, window, fingerprint, digest, offset, total, row_key, identity, budget)
    reply = {**head, **page, **tail}
    if len(_compact(reply)) > budget:
        raise paging.page_exceeds_limit(codec.feature)
    return clean.finish(reply)
