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

Options. Core exposes an entry's options live only through an options flow,
which ha-mcp opened and aborted to match a flow helper's options body. That is a
write-class call and native search does not make it. It reads the stored options instead
(HAMCP-643, D29 method A: :mod:`..native_reads.options_reader`, the screened
options of ``.storage/core.config_entries``, never ``data``). A row matches by
name, or by the screened options text (``match_in_config``); a withheld value
never matches, and no options text reaches a row. A purely numeric query (or a
fuzzy query with a digit token, :func:`.subcalls.body_match_unsafe`) matches no
options text, so search is not an oracle for a numeric secret: rows keep only
the name tier and the bucket is ``not_searched`` ``body_numeric_query``, as the
retired route's A'+ trigger did (HAMCP-501 W6 F1). A read that failed as a
whole leaves every flow-helper row name-only and is ``not_searched``
``body_source_failed`` (null count); a helper entry whose options are absent
from the file, omitted for size, or cut by a cap is counted ``body_not_read``.
The stored file can lag live state by about a second.

The helper domains below are the Core 2026.12.0 integrations whose manifest has
``"integration_type": "helper"`` and ``"config_flow": true`` (read from the
``2026.12.0`` tag). ha-mcp 9.2.0's own list (``_flow_helpers.py``) is not in
this repository, so parity of the domain set is not verified, and a custom
integration's helper entry is not a flow helper here.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..native_reads.options_reader import WITHHELD, OptionsRead, StoredOptions
from . import core_contracts as c
from . import scoring
from .core_reads import INVALID, ReadResult
from .reply import Reasons
from .subcalls import body_match_unsafe

# The name Row 25 withheld from a reviewed flow-helper row (a flow row's
# options). A reply that keeps a flow row counts it in ``fields_withheld``, as
# the retired page scan did.
WITHHELD_NAMES = frozenset({"options_withheld"})

# The fixed disclosure that flow helpers outside FLOW_HELPER_DOMAINS are not
# searched. ``helper_domain_scope`` is its own code in the closed vocabulary
# (HAMCP-643, D66); the retired route's ``upstream_partial`` meant a page of a
# delegated sub-call was partial and is not reused for it.
SCOPE_DISCLOSURE = ("not_searched", "helper", "helper_domain_scope")

FLOW_HELPER_DOMAINS = frozenset({
    "derivative", "filter", "generic_hygrostat", "generic_thermostat", "group",
    "history_stats", "integration", "min_max", "mold_indicator", "random", "statistics",
    "switch_as_x", "template", "threshold", "tod", "trend", "utility_meter",
})


def _matchable(tree: Any) -> Any:
    """The screened options with every withheld node replaced by ``None``
    (``None`` leaves never match), so a withheld value cannot match and the
    sentinel's own text is not searchable."""

    if tree is WITHHELD:
        return None
    if isinstance(tree, dict):
        return {key: _matchable(value) for key, value in tree.items()}
    if isinstance(tree, list):
        return [_matchable(value) for value in tree]
    return tree


def project_entry(entry: Mapping, options: StoredOptions | None = None, *,
                  query: str = "", exact_match: bool = False,
                  body_unsafe: bool = False) -> dict | None:
    """One flow-helper row, or ``None`` when ``entry`` is not a flow helper or
    neither its title nor its screened options match the query.

    Only ``entry_id``, ``domain`` and ``title`` are read from ``entry``;
    ``data``, ``options`` and every other key are ignored, so none can reach
    the row. ``options`` is the screened stored options of the same entry
    (:class:`StoredOptions`) or ``None`` for a name-only match. ``body_unsafe``
    keeps only the name tier (no options text is matched).
    """

    if not isinstance(entry, Mapping):
        return None
    entry_id, domain, title = entry.get("entry_id"), entry.get("domain"), entry.get("title")
    if (type(entry_id) is not str or not entry_id or type(domain) is not str
            or domain not in FLOW_HELPER_DOMAINS or type(title) is not str or not title):
        return None
    query_lower = query.lower()
    if body_unsafe:
        score = scoring.name_tier(query_lower, (title,), exact=exact_match)
        if score is None:
            return None
        return {"entry_id": entry_id, "helper_type": domain, "name": title, "score": score,
                "match_in_name": True, "match_in_config": False, "match_in_references": False}
    name_score = scoring.name_tier(query_lower, (title,), exact=False) or 0
    config_score = 0
    if options is not None and not options.omitted and options.domain == domain:
        config_score = scoring.config_match_score(_matchable(options.options), query_lower,
                                                  exact_match)
    total, threshold, in_name = scoring.deep_match_score(
        title, title, name_score, config_score, query_lower, exact_match)
    if total < threshold:
        return None
    return {"entry_id": entry_id, "helper_type": domain, "name": title, "score": total,
            "match_in_name": in_name, "match_in_config": config_score >= threshold,
            "match_in_references": False}


def search_rows(result: ReadResult, options: OptionsRead | None, *, query: str,
                exact_match: bool, reasons: Reasons) -> list:
    """The flow-helper rows over the ``config_entries`` read and the stored
    options read, as ``(record, body_read)`` pairs in entry id order, and the
    disclosures.

    A ``config_entries`` read that did not finish is ``not_searched``
    ``read_failed`` (null count); dropped rows, and a helper entry with an
    unusable field, are counted as ``read_failed``. ``options`` is ``None``
    when no options read was made (every helper entry is ``body_not_read``),
    a failed read (``body_source_failed``, rows name-only), or the read. For a
    read, a helper entry with no stored options, with options omitted for
    size, or cut by a cap is counted ``body_not_read``; a matching row of an
    entry whose options were read has ``body_read`` true. Under a numeric query
    (``body_numeric_query``) no options text is matched, so no row has
    ``body_read`` and ``body_not_read`` is not counted.
    """

    # A flow helper of a custom integration, or of a Core integration outside the
    # 17 domains, is not searched. The retired route flagged such entries
    # ``helper_unsearched`` (page partial, ``upstream_partial``); native cannot
    # tell them apart without reading them, so every reply that asks for helpers
    # says so, with a null count, and is never complete.
    reasons.add(*SCOPE_DISCLOSURE, None)
    unsafe = body_match_unsafe(query, exact_match)
    if unsafe:
        reasons.add("not_searched", "helper", "body_numeric_query", None)
    if result.status not in (c.COMPLETE, c.PARTIAL) or not isinstance(result.value, Mapping):
        reasons.add("not_searched", "helper", "read_failed", None)
        return []
    reasons.add("not_searched", "helper", "read_failed", result.dropped)
    failed = options is not None and options.status != "read"
    if failed:
        reasons.add("not_searched", "helper", "body_source_failed", None)
    stored = options.entries if options is not None and not failed else {}
    records = []
    helpers = unreadable = not_read = 0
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
        found = None if unsafe else stored.get(entry_id)
        usable = (found is not None and not found.omitted and not found.truncated
                  and found.domain == domain)
        if not usable:
            not_read += 1
        # Only a usable tree is scored; a truncated or mismatched one is counted above.
        record = project_entry({**entry, "entry_id": entry_id}, found if usable and not failed else None,
                               query=query, exact_match=exact_match, body_unsafe=unsafe)
        if record is not None:
            records.append((record, usable))
    reasons.add("not_searched", "helper", "read_failed", unreadable)
    if not failed and not unsafe:
        reasons.add("not_searched", "helper", "body_not_read", not_read if options is not None
                    else helpers)
    return records
