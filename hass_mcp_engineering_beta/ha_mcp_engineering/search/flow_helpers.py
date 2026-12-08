"""Flow-helper rows of native ``ha_search`` (HAMCP-643, release 2.16.0; goal D2:
remove ha-mcp with nothing lost).

A flow helper is a config entry of one of Home Assistant's own helper
integrations (template, group, utility_meter and so on). Its rows used to come
from an internal ``ha_search`` page scan through ha-mcp. They now come from the
config entries the engine already read (``config_entries/get``, the
``config_entries`` Core read), so no request reaches ha-mcp.

What a row carries, as the retired page scan's Row 25 projection admitted it: ``entry_id``,
``helper_type`` (the entry's domain), ``name`` (the entry's title), ``score`` and
the three match flags. A flow-helper row never had an ``entity_id``.

What native search cannot do, disclosed rather than hidden. Core exposes an
entry's options only through an options flow (``POST
/config/config_entries/options/flow``, then ``DELETE``), which ha-mcp opened
and aborted to match a flow helper's options body. That is a write-class call, so
native search does not make it: ``match_in_config`` is always false, a row
matches by name only, and the search counts every flow-helper entry under
``not_searched`` ``body_not_read``. The entry's ``data`` and ``options`` never
reach a row.

The helper domains below are the Core 2026.12.0 integrations whose manifest has
``"integration_type": "helper"`` and ``"config_flow": true`` (read from the
``2026.12.0`` tag). ha-mcp 9.2.0's own list (``_flow_helpers.py``) is not in
this repository, so parity of the domain set is not verified, and a custom
integration's helper entry is not a flow helper here.
"""

from __future__ import annotations

from typing import Mapping

from . import core_contracts as c
from . import scoring
from .core_reads import INVALID, ReadResult
from .reply import Reasons

FLOW_HELPER_DOMAINS = frozenset({
    "derivative", "filter", "generic_hygrostat", "generic_thermostat", "group",
    "history_stats", "integration", "min_max", "mold_indicator", "random", "statistics",
    "switch_as_x", "template", "threshold", "tod", "trend", "utility_meter",
})


def project_entry(entry: Mapping, *, query: str = "", exact_match: bool = False) -> dict | None:
    """One flow-helper row, or ``None`` when ``entry`` is not a flow helper or
    its title does not match the query (the component name tier over the title).

    Only ``entry_id``, ``domain`` and ``title`` are read; ``data``, ``options``
    and every other key are ignored, so none can reach the row.
    """

    if not isinstance(entry, Mapping):
        return None
    entry_id, domain, title = entry.get("entry_id"), entry.get("domain"), entry.get("title")
    if (type(entry_id) is not str or not entry_id or type(domain) is not str
            or domain not in FLOW_HELPER_DOMAINS or type(title) is not str or not title):
        return None
    score = scoring.name_tier(query.lower(), (title,), exact=exact_match)
    if score is None:
        return None
    return {"entry_id": entry_id, "helper_type": domain, "name": title, "score": score,
            "match_in_name": True, "match_in_config": False, "match_in_references": False}


def search_rows(result: ReadResult, *, query: str, exact_match: bool, reasons: Reasons) -> list:
    """The flow-helper rows over the ``config_entries`` read, as
    ``(record, body_read)`` pairs in entry id order, and the disclosures.

    A read that did not finish is ``not_searched`` ``read_failed`` (null
    count); dropped rows, and a helper entry with an unusable ``entry_id``-keyed
    field, are counted as ``read_failed``. Every flow-helper entry is counted
    ``not_searched`` ``body_not_read``: its options are not read (module
    docstring), whether or not its title matched.
    """

    if result.status not in (c.COMPLETE, c.PARTIAL) or not isinstance(result.value, Mapping):
        reasons.add("not_searched", "helper", "read_failed", None)
        return []
    reasons.add("not_searched", "helper", "read_failed", result.dropped)
    records = []
    helpers = unreadable = 0
    for entry_id in sorted(result.value):
        entry = result.value[entry_id]
        domain = entry.get("domain") if isinstance(entry, Mapping) else INVALID
        if domain is INVALID:
            unreadable += 1
            continue
        if domain not in FLOW_HELPER_DOMAINS:
            continue
        helpers += 1
        if type(entry.get("title")) is not str or not entry["title"]:
            unreadable += 1
            continue
        record = project_entry({**entry, "entry_id": entry_id}, query=query, exact_match=exact_match)
        if record is not None:
            records.append((record, False))
    reasons.add("not_searched", "helper", "read_failed", unreadable)
    reasons.add("not_searched", "helper", "body_not_read", helpers)
    return records
