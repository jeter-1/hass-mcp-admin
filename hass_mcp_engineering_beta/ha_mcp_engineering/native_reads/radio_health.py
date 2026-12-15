"""HAMCP-747 (2.18 A1, A2): the ``radios`` section of ``get_system_health``.

Only with ``include_radios=true``. Thread is read from three plain Core
websocket commands (``search/core_reads.py`` ``thread_datasets``,
``otbr_info`` and ``thread_routers``), all admin only in Core 2026.12.2. A
radio's failure never fails the tool or hides another part.

Matter (A2) is one ``matter/network_topology`` read (``refresh`` false),
projected with the HAMCP-231 allowlist (``thread_matter_topology.project_topology``,
imported, never changed): counts, and partitions derived from the reported
Thread links (ruling E5: ``derived_from_links``, never Thread partition ids).
``detail="nodes"`` pages the projected nodes, ``MATTER_PAGE_NODES`` at a time
(ruling E4), each with its links and one ``matter/node_diagnostics`` read.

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
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .. import thread_matter_topology as topology
from ..search import core_contracts as core

SCHEMA = "radio-health-v1"
RADIOS = ("thread", "matter")
SOURCE = "core_websocket"
IDENTIFIER_POLICY = topology.IDENTIFIER_POLICY
MAX_OTBR = 16
MAX_ROUTERS = 64
# The router window the client reads (clients/websocket.py THREAD_ROUTERS_SECONDS
# and THREAD_ROUTERS_QUIET), restated: native reads import no client. A test
# pins the two pairs equal.
WINDOW_SECONDS = 4.0
WINDOW_QUIET = 1.5
# HAMCP-747 (A2). Nodes per ``detail="nodes"`` page (ruling E4), each with one
# ``matter/node_diagnostics`` read, sent one at a time until
# ``MATTER_DEADLINE_SECONDS`` after the topology read began.
MATTER_PAGE_NODES = 16
MATTER_NODE_LINKS = 8
MATTER_MAX_PARTITIONS = 32
MATTER_PARTITION_EXT_PAN_IDS = 4
MATTER_COUNT_KEYS = 16
MATTER_MAX_FABRICS = 8
MATTER_DEADLINE_SECONDS = 20.0
# Diagnostics fields read but never returned: LAN addresses, fabric ids and
# the Thread network name. The raw values (a Thread node's addresses too) are
# observed before projection (``core_reads.matter_diagnostics_identifiers``),
# so text carrying one is withheld.
DIAGNOSTICS_WITHHELD = ("fabric_id", "ip_addresses", "mac_address", "network_name")
# Projected node keys a ``detail="nodes"`` row omits: the Thread network name
# is never returned (#750/HAMCP750-R1-03).
NODE_ROW_OMITTED = ("network_name", "network_name_withheld")
DIAGNOSTICS_STATUSES = frozenset({"ok", "admin_required", "read_error", "no_ha_device", "not_read_deadline"})
PARTITION_BASIS = {"basis": "derived_from_links", "method": "connected_thread_links",
                   "caveat": "not_thread_partition_ids"}

# Per part, and per radio: ``ok`` or one of these.
PART_STATUSES = frozenset({
    "admin_required", "integration_not_loaded", "read_error", "malformed_upstream_response",
    "upstream_response_too_large", "schema_below_13",
})
RADIO_OUTCOMES = frozenset({"ok", "partial", "admin_required", "integration_not_loaded", "read_error",
                            "schema_below_13"})
RADIOS_OUTCOMES = frozenset({"ok", "partial", "radios_admin_required"})
COMPLETENESS_NOTES = frozenset({
    "discovery_window_only", "routers_capped", "datasets_truncated", "field_drift", "text_withheld",
    "nodes_capped", "links_capped", "links_unresolved", "partitions_capped", "diagnostics_partial",
    "diagnostics_deadline",
})
# Notes that state what the source covers; every other note makes a radio partial.
_COVERAGE_NOTES = frozenset({"discovery_window_only", "links_unresolved"})
_STATUS_BY_REASON = {
    "schema_below_13": "schema_below_13",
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
    # An absent capability (no integration, a Matter Server below schema 13)
    # is not a fault.
    if all(outcome in ("ok", "integration_not_loaded", "schema_below_13") for outcome in outcomes):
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


# HAMCP-747 (A2): Matter.

@dataclass
class MatterGraph:
    """One ``matter/network_topology`` read, projected off the event loop.

    ``identities`` are the projected nodes' upstream ids, in order: the page
    membership a cursor binds (keyed digest only; never returned).
    """

    status: str
    drift: bool = False
    aliases: Any = field(default_factory=topology.AliasTable)
    screen: Any = field(default_factory=topology._Screen)
    projection: dict | None = None
    identities: tuple = ()
    partitions: dict | None = None
    node_partition: dict = field(default_factory=dict)


def _counts(values) -> dict:
    counted = Counter("unset" if value is None else value for value in values)
    ordered = sorted(counted.items(), key=lambda item: (-item[1], item[0]))
    kept = dict(ordered[:MATTER_COUNT_KEYS])
    rest = sum(count for _key, count in ordered[MATTER_COUNT_KEYS:])
    if rest:
        kept["_other"] = rest
    return kept


def _partitions(nodes: list[dict], connections: list[dict]) -> tuple[dict, dict]:
    """Connected groups of Thread nodes over the reported Thread links
    (ruling E5): a link joins two Thread nodes unless both state different
    extended PAN ids. Derived, never a Thread partition id."""

    thread = {node["id"]: node for node in nodes if node["network_type"] == "thread"}
    parent = {reference: reference for reference in thread}

    def root(reference):
        while parent[reference] != reference:
            parent[reference] = parent[parent[reference]]
            reference = parent[reference]
        return reference

    for link in connections:
        source, target = thread.get(link["source"]), thread.get(link["target"])
        if link["network"] != "thread" or source is None or target is None:
            continue
        pans = {source["ext_pan_id"], target["ext_pan_id"]} - {None}
        if len(pans) > 1:
            continue
        parent[root(source["id"])] = root(target["id"])
    groups: dict[str, list[dict]] = {}
    for node in thread.values():
        groups.setdefault(root(node["id"]), []).append(node)
    order = {node["id"]: index for index, node in enumerate(nodes)}
    ranked = sorted(groups.values(), key=lambda members: (-len(members), order[members[0]["id"]]))
    node_partition = {}
    items = []
    for index, members in enumerate(ranked, start=1):
        reference = f"d{index}"
        for node in members:
            node_partition[node["id"]] = reference
        if index <= MATTER_MAX_PARTITIONS:
            pans = sorted({node["ext_pan_id"] for node in members} - {None})
            items.append({
                "ref": reference, "nodes": len(members),
                "border_routers": sum(1 for node in members if node["kind"] == "border_router"),
                "ext_pan_ids": pans[:MATTER_PARTITION_EXT_PAN_IDS],
                "ext_pan_ids_truncated": len(pans) > MATTER_PARTITION_EXT_PAN_IDS,
            })
    partitions = {**PARTITION_BASIS, "items": items, "total": len(ranked),
                  "truncated": len(ranked) > MATTER_MAX_PARTITIONS}
    return partitions, node_partition


def prepare_matter(result) -> MatterGraph:
    """The topology read's projection; synchronous and bounded by the read
    (at most ``core_reads.MATTER_MAX_NODES`` nodes and
    ``MATTER_MAX_CONNECTIONS`` links), so the caller runs it in a worker
    thread. Nothing is screened yet: ``matter_section`` screens only the text
    it returns."""

    graph = MatterGraph(status=_part_status(result), drift="field_drift" in result.partial)
    if graph.status != "ok":
        return graph
    try:
        projection = topology.project_topology(result.value, graph.aliases, graph.screen)
    except topology.SectionRefused as exc:
        graph.status = exc.reason if exc.reason in PART_STATUSES else "malformed_upstream_response"
        graph.screen.fields.clear()
        return graph
    projection.pop("upstream_activity", None)
    graph.projection = projection
    graph.identities = tuple(node["id"] for node in result.value["nodes"][:topology.MAX_NODES])
    graph.partitions, graph.node_partition = _partitions(projection["nodes"], projection["connections"])
    return graph


def _links(reference: str, connections: list[dict]) -> list[dict]:
    links = []
    for link in connections:
        if reference not in (link["source"], link["target"]):
            continue
        outbound = link["source"] == reference
        links.append({
            "peer": link["target"] if outbound else link["source"],
            "network": link["network"],
            "strength": link["strength"],
            "outbound": link["source_to_target"] if outbound else link["target_to_source"],
            "inbound": link["target_to_source"] if outbound else link["source_to_target"],
            "via_route_table": link["via_route_table"],
            "path_cost": link["path_cost"],
        })
    return links


def _diagnostics(result, aliases, screen) -> dict:
    """One node's ``matter/node_diagnostics`` row; ``DIAGNOSTICS_WITHHELD`` are
    dropped. The raw values were observed when the reply was read; the
    projected MAC and addresses are observed again here."""

    if result.status == core.UNAVAILABLE:
        return {"status": "admin_required" if result.reason == "permission_failure" else "read_error"}
    value = result.value
    aliases.observe(value.get("mac_address"))
    for address in value.get("ip_addresses") or ():
        aliases.observe(address)
    fabrics = list(value.get("active_fabrics") or ())
    row: dict[str, Any] = {"status": "ok"}
    screen.text(row, "network_type", value.get("network_type"), topology.NAME_CHARS)
    screen.text(row, "node_type", value.get("node_type"), topology.NAME_CHARS)
    row["available"] = value.get("available")
    row["active_fabric_index"] = value.get("active_fabric_index")
    kept = []
    for fabric in fabrics[:MATTER_MAX_FABRICS]:
        item = {"fabric_index": fabric.get("fabric_index"), "vendor_id": fabric.get("vendor_id")}
        screen.text(item, "vendor_name", fabric.get("vendor_name"), topology.NAME_CHARS)
        screen.text(item, "fabric_label", fabric.get("fabric_label"), topology.NAME_CHARS)
        kept.append(item)
    row["fabrics"] = kept
    row["fabrics_total"] = len(fabrics)
    row["fabrics_truncated"] = len(fabrics) > MATTER_MAX_FABRICS
    return row


def matter_section(graph: MatterGraph, *, read_at: str, known_secrets: tuple, window=(),
                   diagnostics=None, deadline: bool = False) -> tuple[dict, Any, list[dict]]:
    """The Matter radio, its screen summary and the rows of ``window``.

    ``window`` is the projected nodes of one ``detail="nodes"`` page;
    ``diagnostics`` maps a node's ``id`` to its diagnostics ``ReadResult``
    (a node with a device id that is missing was not read before the
    deadline). Only the text of ``window``'s rows is screened and returned;
    the summary carries closed vocabularies and counts only.
    """

    diagnostics = diagnostics or {}
    screen = graph.screen
    notes = set()
    if graph.drift:
        notes.add("field_drift")
    rows: list[dict] = []
    activity: list[str] = []
    part: dict[str, Any] = {"status": graph.status}
    if graph.status == "ok":
        projection = graph.projection
        kept = {id(node) for node in window}
        screen.fields[:] = [entry for entry in screen.fields if id(entry[0]) in kept]
        found: dict[str, dict] = {}
        for node in window:
            if node["ha_device_id"] is None:
                found[node["id"]] = {"status": "no_ha_device"}
            elif node["id"] not in diagnostics:
                found[node["id"]] = {"status": "not_read_deadline"}
            else:
                result = diagnostics[node["id"]]
                found[node["id"]] = _diagnostics(result, graph.aliases, screen)
                if "field_drift" in result.partial:
                    notes.add("field_drift")
        # Diagnostics addresses are observed above, so text carrying one is withheld here.
        screen.apply(graph.aliases, known_secrets)
        for node in window:
            row = {key: value for key, value in node.items() if key not in NODE_ROW_OMITTED}
            row["partition"] = graph.node_partition.get(node["id"])
            links = _links(node["id"], projection["connections"])
            row["links"] = links[:MATTER_NODE_LINKS]
            row["links_total"] = len(links)
            row["links_truncated"] = len(links) > MATTER_NODE_LINKS
            row["diagnostics"] = found[node["id"]]
            rows.append(row)
        activity = list(topology.UPSTREAM_ACTIVITY[topology.TOPOLOGY])
        if diagnostics:
            activity.append("node_diagnostics_read")
        statuses = {row["diagnostics"]["status"] for row in rows}
        if projection["nodes_truncated"]:
            notes.add("nodes_capped")
        if projection["connections_truncated"]:
            notes.add("links_capped")
        if projection["connections_dropped_unresolved"]:
            notes.add("links_unresolved")
        if graph.partitions["truncated"]:
            notes.add("partitions_capped")
        if statuses & {"admin_required", "read_error"}:
            notes.add("diagnostics_partial")
        if deadline or "not_read_deadline" in statuses:
            notes.add("diagnostics_deadline")
        nodes = projection["nodes"]
        links = projection["connections"]
        part = {
            "status": "ok",
            "graph_assembled_at": projection["graph_assembled_at"],
            "observation_age": projection["observation_age"],
            "coverage": projection["coverage"],
            "connection_semantics": projection["connection_semantics"],
            "nodes": {
                "total": projection["total"]["nodes"], "summarized": len(nodes),
                "by_kind": _counts(node["kind"] for node in nodes),
                "by_role": _counts(node["role"] for node in nodes),
                "by_network_type": _counts(node["network_type"] for node in nodes),
                "availability": {
                    "available": sum(1 for node in nodes if node["available"] is True),
                    "unavailable": sum(1 for node in nodes if node["available"] is False),
                    "unknown": sum(1 for node in nodes if node["available"] is None),
                },
                "identity": _counts(node["identity"] for node in nodes),
            },
            "links": {
                "total": projection["total"]["connections"], "summarized": len(links),
                "unresolved": projection["connections_dropped_unresolved"],
                "by_network": _counts(link["network"] for link in links),
                "by_strength": _counts(link["strength"] for link in links),
            },
            "partitions": graph.partitions,
        }
    else:
        screen.fields.clear()
    if screen.withheld:
        notes.add("text_withheld")

    if graph.status == "ok":
        outcome = "partial" if notes - _COVERAGE_NOTES else "ok"
    elif graph.status in ("admin_required", "integration_not_loaded", "schema_below_13"):
        outcome = graph.status
    else:
        outcome = "read_error"
    section = {
        "outcome": outcome,
        "source": SOURCE,
        "read_at": read_at,
        "complete": outcome == "ok",
        "completeness": sorted(notes),
        "withheld_text_count": screen.withheld,
        "topology": part,
        "upstream_activity": activity,
    }
    return section, screen.summary(), rows
