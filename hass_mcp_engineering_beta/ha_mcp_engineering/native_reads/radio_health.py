"""HAMCP-747 (2.18 A1): the ``radios`` section of ``get_system_health``.

Only with ``include_radios=true``. Thread is read from three plain Core
websocket commands (``search/core_reads.py`` ``thread_datasets``,
``otbr_info`` and ``thread_routers``), all admin only in Core 2026.12.2. A
radio's failure never fails the tool or hides another part.

Identifier policy ``opaque_per_response_v1`` (the HAMCP-231 policy and its
``AliasTable``): an extended address becomes ``x<k>`` and a border agent id
``b<k>``, counters for this response only. Every identifier is observed
before any kept text is screened, so a name that carries one is withheld
(``None``). Kept network-level values are the extended PAN id, the PAN id and
the channel. A credential-shaped key refuses its part; ``otbr/info``'s
``active_dataset_tlvs`` is dropped by ``core_reads`` before this module
reads the reply. Upstream error text is never read.
"""

from __future__ import annotations

import re
from typing import Any

from .. import thread_matter_topology as topology
from ..search import core_contracts as core

SCHEMA = "radio-health-v1"
RADIOS = ("thread",)
SOURCE = "core_websocket"
IDENTIFIER_POLICY = topology.IDENTIFIER_POLICY
MAX_OTBR = 16
MAX_ROUTERS = 64
# The router window the client reads (clients/websocket.py THREAD_ROUTERS_SECONDS
# and THREAD_ROUTERS_QUIET), restated: native reads import no client. A test
# pins the two pairs equal.
WINDOW_SECONDS = 4.0
WINDOW_QUIET = 1.5

# Per part, and per radio: ``ok`` or one of these.
PART_STATUSES = frozenset({
    "admin_required", "integration_not_loaded", "read_error", "malformed_upstream_response",
    "upstream_response_too_large",
})
RADIO_OUTCOMES = frozenset({"ok", "partial", "admin_required", "integration_not_loaded", "read_error"})
RADIOS_OUTCOMES = frozenset({"ok", "partial", "radios_admin_required"})
COMPLETENESS_NOTES = frozenset({
    "discovery_window_only", "routers_capped", "datasets_truncated", "field_drift", "text_withheld",
})
_STATUS_BY_REASON = {
    "permission_failure": "admin_required",
    "integration_not_loaded": "integration_not_loaded",
    "invalid_response": "malformed_upstream_response",
    "inventory_bound_exceeded": "upstream_response_too_large",
    "response_too_large": "upstream_response_too_large",
}
# What each read makes Core do, disclosed only when it was sent.
UPSTREAM_ACTIVITY = {
    "datasets": "dataset_store_read",
    "otbr": "otbr_api_read",
    "border_routers": "mdns_browse",
}
_HEX16 = re.compile(r"[0-9a-f]{16}\Z", re.ASCII)
_SEPARATORS = re.compile(r"[:\- ]", re.ASCII)


def _ext_pan_id(value: Any) -> str | None:
    """Lowercase 16-digit hex without separators, or ``None``."""

    if value is None:
        return None
    if type(value) is not str:
        raise topology.SectionRefused("malformed_upstream_response")
    normalized = _SEPARATORS.sub("", value.lower())
    if normalized.startswith("0x"):
        normalized = normalized[2:]
    if not _HEX16.fullmatch(normalized):
        raise topology.SectionRefused("malformed_upstream_response")
    return normalized


def _identifier(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if type(value) is str:
        return value
    raise topology.SectionRefused("malformed_upstream_response")


def _part_status(result) -> str:
    if result.status != core.UNAVAILABLE:
        return "ok"
    return _STATUS_BY_REASON.get(result.reason, "read_error")


def _otbr_rows(rows, aliases, screen) -> dict:
    items = []
    for row in rows[:MAX_OTBR]:
        extended = _identifier(row["extended_address"])
        agent = _identifier(row["border_agent_id"])
        channel = row["channel"]
        if channel is not None and (type(channel) is not int or not 0 <= channel <= 0xFFFF):
            raise topology.SectionRefused("malformed_upstream_response")
        items.append({
            "extended_address_ref": aliases.extended_ref(extended) if extended else None,
            "border_agent_ref": aliases.agent_ref(agent) if agent else None,
            "channel": channel,
            "extended_pan_id": _ext_pan_id(row["extended_pan_id"]),
        })
    return {"status": "ok", "items": items, "total": len(rows), "truncated": len(rows) > MAX_OTBR}


def _router_rows(value, otbr_addresses, aliases, screen) -> dict:
    routers = value["routers"]
    items = []
    for row in routers[:MAX_ROUTERS]:
        extended = _identifier(row["extended_address"])
        agent = _identifier(row["border_agent_id"])
        unconfigured = row["unconfigured"]
        if unconfigured is not None and type(unconfigured) is not bool:
            raise topology.SectionRefused("malformed_upstream_response")
        item: dict[str, Any] = {
            "extended_address_ref": aliases.extended_ref(extended) if extended else None,
            "border_agent_ref": aliases.agent_ref(agent) if agent else None,
        }
        for key in ("brand", "vendor_name", "model_name", "thread_version", "network_name"):
            screen.text(item, key, row[key], topology.NAME_CHARS)
        item["extended_pan_id"] = _ext_pan_id(row["extended_pan_id"])
        item["unconfigured"] = unconfigured
        item["otbr_entry"] = bool(extended) and topology.normalize_identifier(extended) in otbr_addresses
        items.append(item)
    return {
        "status": "ok", "items": items, "total": len(routers),
        "truncated": value["truncated"] or len(routers) > MAX_ROUTERS,
        "window": {"seconds": WINDOW_SECONDS, "quiet_seconds": WINDOW_QUIET,
                   "end": value["end"]},
        "coverage": "routers_seen_in_window",
        "discovery": "mdns_browse",
    }


def _observe(aliases, rows) -> None:
    for row in rows:
        aliases.observe(row.get("extended_address"))
        aliases.observe(row.get("border_agent_id"))


def _observe_datasets(aliases, value) -> None:
    # ``project_datasets`` observes these too, but only after its credential
    # check: a refused dataset part must still screen its ids out of the
    # other parts' text. At most ``core_reads.THREAD_MAX_DATASETS`` records.
    records = value.get("datasets") if type(value) is dict else None
    for record in records if type(records) is list else ():
        if type(record) is dict:
            aliases.observe(record.get("preferred_extended_address"))
            aliases.observe(record.get("preferred_border_agent_id"))


def thread_section(datasets, otbr, routers, *, read_at: str, known_secrets: tuple) -> tuple[dict, Any]:
    """The Thread radio and its screen summary (``SanitizationResult``).

    Each argument is the ``ReadResult`` of its read. A part that fails or
    refuses is ``{"status": <closed status>}``; the others still return.
    """

    aliases = topology.AliasTable()
    screen = topology._Screen()
    parts: dict[str, dict] = {}
    statuses: dict[str, str] = {}
    drift = False
    reads = (("datasets", datasets), ("otbr", otbr), ("border_routers", routers))
    for name, result in reads:
        statuses[name] = _part_status(result)
        drift = drift or "field_drift" in result.partial
    # Every identifier first, so the screen below knows them all.
    if statuses["datasets"] == "ok":
        _observe_datasets(aliases, datasets.value)
    if statuses["otbr"] == "ok":
        _observe(aliases, otbr.value)
    if statuses["border_routers"] == "ok":
        _observe(aliases, routers.value["routers"])
    otbr_addresses = {topology.normalize_identifier(row["extended_address"]) for row in otbr.value
                      if type(row.get("extended_address")) is str} if statuses["otbr"] == "ok" else set()
    builders = {
        "datasets": lambda: topology.project_datasets(datasets.value, aliases, screen),
        "otbr": lambda: _otbr_rows(otbr.value, aliases, screen),
        "border_routers": lambda: _router_rows(routers.value, otbr_addresses, aliases, screen),
    }
    for name in ("datasets", "otbr", "border_routers"):
        if statuses[name] != "ok":
            parts[name] = {"status": statuses[name]}
            continue
        queued = len(screen.fields)
        try:
            part = builders[name]()
        except topology.SectionRefused as exc:
            del screen.fields[queued:]
            statuses[name] = exc.reason if exc.reason in PART_STATUSES else "malformed_upstream_response"
            parts[name] = {"status": statuses[name]}
            continue
        part.pop("upstream_activity", None)
        parts[name] = part
    screen.apply(aliases, known_secrets)

    notes = set()
    if statuses["border_routers"] == "ok":
        notes.add("discovery_window_only")
        if parts["border_routers"]["truncated"]:
            notes.add("routers_capped")
    if statuses["datasets"] == "ok" and parts["datasets"]["truncated"]:
        notes.add("datasets_truncated")
    if drift:
        notes.add("field_drift")
    if screen.withheld:
        notes.add("text_withheld")

    # Only the OTBR integration missing is a house without an OpenThread
    # border router (an eero-only network, for one), not a failure.
    considered = {name: status for name, status in statuses.items()
                  if not (name == "otbr" and status == "integration_not_loaded")}
    failed = {name for name, status in considered.items() if status != "ok"}
    if considered and all(status == "admin_required" for status in considered.values()):
        outcome = "admin_required"
    elif all(status == "integration_not_loaded" for status in statuses.values()):
        outcome = "integration_not_loaded"
    elif len(failed) == len(considered):
        outcome = "read_error"
    elif failed or notes - {"discovery_window_only"}:
        outcome = "partial"
    else:
        outcome = "ok"
    # Core refuses an unloaded command or a non-admin caller before acting.
    sent = [UPSTREAM_ACTIVITY[name] for name, result in reads
            if result.reason not in ("integration_not_loaded", "permission_failure")]
    section = {
        "outcome": outcome,
        "source": SOURCE,
        "read_at": read_at,
        "complete": outcome == "ok" and not notes - {"discovery_window_only"},
        "completeness": sorted(notes),
        "withheld_text_count": screen.withheld,
        **parts,
        "upstream_activity": sent,
    }
    return section, screen.summary()


def radios_outcome(sections: dict[str, dict]) -> str:
    outcomes = [section["outcome"] for section in sections.values()]
    if outcomes and all(outcome == "admin_required" for outcome in outcomes):
        return "radios_admin_required"
    if all(outcome in ("ok", "integration_not_loaded") for outcome in outcomes):
        return "ok"
    return "partial"


def radios(sections: dict[str, dict]) -> dict:
    return {
        "schema": SCHEMA,
        "requested": list(sections),
        "identifier_policy": IDENTIFIER_POLICY,
        "outcome": radios_outcome(sections),
        **sections,
    }
