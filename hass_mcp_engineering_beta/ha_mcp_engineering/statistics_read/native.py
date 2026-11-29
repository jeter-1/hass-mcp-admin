"""Native Home Assistant Core statistics reads for ``get_statistics`` (HAMCP-547).

Engineering builds every command; the module holds only the three read
command literals of ``contracts.COMMANDS``. Each is one WebSocket
``command()`` under ``SINGLE_READ`` (one attempt, no redirect, a 1 MiB
reply bound). The read runs only under the tool's own Core lease: the
authority (the route generation for ``contracts.CORE_REQUIREMENTS``, the
observed Core version and the request's Core dispatch authorizer) is taken
once, and compared before and after every command, as
``backup_inventory.service`` does; the transport checks the authorizer again
before dispatch.

Pinned Core 2026.11.3 representation (``components/recorder``):

- ``get_statistics_metadata`` and ``list_statistic_ids`` reply with a list of
  ``{statistic_id, display_unit_of_measurement, has_mean, mean_type,
  has_sum, name, source, statistics_unit_of_measurement, unit_class}``
  (``statistics.py:1147-1165``). ``mean_type`` is 0, 1 or 2
  (``StatisticMeanType``).
- ``statistics_during_period`` replies with ``{statistic_id: [row, ...]}``;
  an id without rows is absent. Each row is ``start`` and ``end`` (integer
  epoch milliseconds, ``websocket_api.py:239-245``) and exactly the requested
  types the id has, each ``float`` or null (``statistics.py:2578-2659``).

A failed command fails the call with a closed cause; the transport's own
error code is restored, so the call's error is this tool's.
"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from ..clients.single_read import SINGLE_READ
from ..errors import (
    AuthorizationError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..observability import METRICS
from ..request_context import current_telemetry
from . import contracts as c


VERSION = c.NATIVE_VERSION
CONTRACT = (f"{c.METADATA_COMMAND}{{statistic_ids}}+{c.ROWS_COMMAND}"
            f"{{start_time,end_time,statistic_ids[1],period,types}}+{c.INVENTORY_COMMAND}|core-2026.11.3")
PROVENANCE = ("Home Assistant Core WebSocket recorder statistics reads; one statistic id per row command; "
              "one attempt; 1 MiB reply bound; no fallback")

METADATA_KEYS = frozenset({
    "statistic_id", "display_unit_of_measurement", "has_mean", "mean_type", "has_sum", "name", "source",
    "statistics_unit_of_measurement", "unit_class",
})
_OPTIONAL_TEXT = ("display_unit_of_measurement", "name", "statistics_unit_of_measurement", "unit_class")


class Invalid(ValueError):
    """The reply is not the pinned representation."""


def _metadata_entry(entry: Any) -> dict:
    if (type(entry) is not dict or set(entry) != METADATA_KEYS
            or not c.valid_statistic_id(entry["statistic_id"])
            or type(entry["has_mean"]) is not bool or type(entry["has_sum"]) is not bool
            or type(entry["mean_type"]) is not int or entry["mean_type"] not in c.MEAN_TYPES
            or type(entry["source"]) is not str
            or not all(entry[key] is None or type(entry[key]) is str for key in _OPTIONAL_TEXT)):
        raise Invalid
    return entry


def parse_metadata(reply: Any, requested: tuple[str, ...]) -> dict[str, dict]:
    """``statistic_id`` -> entry for the requested ids Core has metadata for."""

    if type(reply) is not list:
        raise Invalid
    found: dict[str, dict] = {}
    for entry in reply:
        entry = _metadata_entry(entry)
        statistic_id = entry["statistic_id"]
        if statistic_id not in requested or statistic_id in found:
            raise Invalid
        found[statistic_id] = entry
    return found


def parse_inventory(reply: Any) -> tuple[list[dict], int]:
    """(entries with a usable id form, ids withheld for an unusable one)."""

    if type(reply) is not list:
        raise Invalid
    entries, withheld, seen = [], 0, set()
    for entry in reply:
        if type(entry) is not dict or set(entry) != METADATA_KEYS:
            raise Invalid
        if type(entry["statistic_id"]) is not str:
            raise Invalid
        if not c.valid_statistic_id(entry["statistic_id"]):
            # An id this tool cannot be asked for is counted, never shown.
            withheld += 1
            continue
        entry = _metadata_entry(entry)
        if entry["statistic_id"] in seen:
            raise Invalid
        seen.add(entry["statistic_id"])
        entries.append(entry)
    return entries, withheld


def parse_rows(reply: Any, statistic_id: str, start_ms: int, end_ms: int, period: str,
               types: tuple[str, ...]) -> list[tuple[int, int, tuple]]:
    """``(start, end, values)`` per row, ascending, as Core returned them."""

    if type(reply) is not dict or not set(reply) <= {statistic_id}:
        raise Invalid
    rows = reply.get(statistic_id, [])
    if type(rows) is not list:
        raise Invalid
    keys = {"start", "end", *types}
    parsed: list[tuple[int, int, tuple]] = []
    step = c.STEP_MS.get(period)
    for row in rows:
        if type(row) is not dict or set(row) != keys:
            raise Invalid
        start, end = row["start"], row["end"]
        if type(start) is not int or type(end) is not int or start % 1000 or end <= start:
            raise Invalid
        if parsed and start <= parsed[-1][0]:
            raise Invalid
        if step is not None:
            # 5minute and hour rows: on the grid, one step long, inside the
            # requested window (Core selects start >= start_time, < end_time).
            if start % step or end - start != step or not start_ms <= start < end_ms:
                raise Invalid
        elif end - start < c.MIN_PERIOD_MS[period]:
            raise Invalid
        values = tuple(row[name] for name in types)
        if not all(c.finite_or_null(value) for value in values):
            raise Invalid
        parsed.append((start, end, values))
    return parsed


class StatisticsReader:
    """Reads under one call's Core authority; counts its Core commands."""

    version = VERSION
    contract = CONTRACT
    provenance = PROVENANCE
    # The tool's Core requirements; get_state_runs' subclass names its own.
    requirements = c.CORE_REQUIREMENTS

    def __init__(self, client: Any, core_runtime: Any, *, known_secrets: tuple[str, ...] = ()):
        self.client = client
        self.core_runtime = core_runtime
        self.known_secrets = tuple(dict.fromkeys(secret for secret in known_secrets if secret))
        self.core_reads = 0
        self._authority = None

    def ready(self) -> bool:
        """The tool's Core authority is installed (no Core call)."""

        telemetry = current_telemetry()
        return (self.client is not None and self.core_runtime is not None and telemetry is not None
                and telemetry.core_dispatch_authorizer is not None)

    def current(self) -> bool:
        """The tool's Core lease still authorizes a Core read."""

        telemetry = current_telemetry()
        return self.ready() and telemetry.authorize_core_dispatch() is True

    def authority(self):
        try:
            status = self.core_runtime.route_status(self.requirements)
            observation = self.core_runtime.current_observation
        except Exception:
            raise c.StatisticsReadError("authority_unavailable") from None
        if (type(status) is not dict or status.get("available") is not True
                or status.get("generation") is None or observation is None or not self.current()):
            raise c.StatisticsReadError("authority_unavailable")
        return status["generation"], observation.version

    def open(self) -> None:
        """Commit the call's Core authority, immediately before the first command."""

        self._authority = self.authority()

    def _recheck(self) -> None:
        if self._authority is None:
            raise c.StatisticsReadError("authority_unavailable")
        try:
            same = self.authority() == self._authority
        except c.StatisticsReadError:
            same = False
        if not same:
            raise c.StatisticsReadError("statistics_unavailable", cause="provider_authority_changed")

    async def _command(self, payload: dict) -> Any:
        if payload.get("type") not in c.COMMANDS:
            raise c.StatisticsReadError("statistics_unavailable", cause="representation_invalid")
        self._recheck()
        telemetry = current_telemetry()
        prior_error = telemetry.error_code
        attempts_before = telemetry.ha_request_count
        cause, detail = None, None
        self.core_reads += 1
        token = SINGLE_READ.set(True)
        try:
            reply = await self.client.command(dict(payload))
        except asyncio.CancelledError:
            raise
        except HomeAssistantTimeoutError:
            cause = "core_read_timeout"
        except (HomeAssistantApiError, AuthorizationError):
            cause = "core_read_failed"
        except HomeAssistantUnavailableError:
            cause = "provider_authority_changed" if not self.current() else "core_read_unavailable"
        except aiohttp.WSMessageTypeError:
            # aiohttp 3.14.4: a reply frame over the 1 MiB bound arrives as an
            # ERROR message, which receive_json raises as this TypeError. A
            # close or another non-text frame raises it too, so they share
            # the label.
            cause, detail = "core_read_failed", "response_too_large"
        except (ValueError, AttributeError):
            # A reply that is not JSON, or a frame that is not an object.
            cause = "representation_invalid"
        except Exception:
            # Exception text and provider values never enter the reply.
            cause = "core_read_unavailable"
        finally:
            SINGLE_READ.reset(token)
            # A failed command is this tool's closed error, not the call's
            # transport error.
            telemetry.error_code = prior_error
            METRICS.record_provider_result(
                "direct_ha_api", "failed" if cause else "complete",
                dispatched=telemetry.ha_request_count > attempts_before,
            )
        if cause is not None:
            raise c.StatisticsReadError("statistics_unavailable", cause=cause, detail=detail)
        self._recheck()
        return reply

    async def metadata(self, statistic_ids: tuple[str, ...]) -> dict[str, dict]:
        # An empty list reads every id's metadata; never sent.
        if not statistic_ids or not all(c.valid_statistic_id(item) for item in statistic_ids):
            raise c.StatisticsReadError("statistics_unavailable", cause="representation_invalid")
        reply = await self._command({"type": c.METADATA_COMMAND, "statistic_ids": list(statistic_ids)})
        try:
            return parse_metadata(reply, statistic_ids)
        except Invalid:
            raise c.StatisticsReadError("statistics_unavailable", cause="representation_invalid") from None

    async def rows(self, statistic_id: str, start_ms: int, end_ms: int, period: str,
                   types: tuple[str, ...]) -> list[tuple[int, int, tuple]]:
        if (not c.valid_statistic_id(statistic_id) or period not in c.PERIODS or not types
                or not set(types) <= set(c.TYPES) or not 0 <= start_ms < end_ms):
            raise c.StatisticsReadError("statistics_unavailable", cause="representation_invalid")
        reply = await self._command({
            "type": c.ROWS_COMMAND,
            "start_time": c.format_utc(start_ms),
            "end_time": c.format_utc(end_ms),
            "statistic_ids": [statistic_id],
            "period": period,
            "types": list(types),
        })
        try:
            return parse_rows(reply, statistic_id, start_ms, end_ms, period, types)
        except Invalid:
            raise c.StatisticsReadError("statistics_unavailable", cause="representation_invalid") from None

    async def inventory(self) -> tuple[list[dict], int]:
        reply = await self._command({"type": c.INVENTORY_COMMAND})
        try:
            return parse_inventory(reply)
        except Invalid:
            raise c.StatisticsReadError("statistics_unavailable", cause="representation_invalid") from None


def known_secrets_for(settings: Any) -> tuple[str, ...]:
    """The redaction set of the history slices reader (HAMCP-511)."""

    from ..configuration import parse_upstream_dashboard_endpoint

    endpoint = parse_upstream_dashboard_endpoint(settings.upstream_dashboard_mcp_url)
    return tuple(dict.fromkeys(
        value for value in (settings.access_secret, settings.ha_token,
                            *(endpoint.secret_values if endpoint else ()))
        if value
    ))
