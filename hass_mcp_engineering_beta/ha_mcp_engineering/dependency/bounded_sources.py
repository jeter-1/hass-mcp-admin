"""Name every source whose dependency analysis hit a bound (HAMCP-226, HAAC-E002a).

The dependency index already holds the identity of each automation, blueprint
and script whose obligation ledger ended in ``coverage_failure``; before
HAMCP-226 the outputs reported only a count. ``bounded_source_entries``
turns those obligations into a bounded, deterministic list::

    {source_type, source_id, source_entity_id, reason_code, bound, bound_value,
     bound_cause, extraction_reason}

``bound`` names the limit from ``bound_table()``, whose values are read from
the constants the analysers enforce, never restated. HAMCP-308: when an
obligation's own evidence lost detail and its own reason names no bound,
``bound_cause`` says which evidence field lost it and how
(``{field, kind, constant, bound_value, observed_bytes}``; a ``sanitized``
loss is not a bound and carries no constant, value or byte count), and
``extraction_reason`` keeps the obligation's own reason. A reason code the table
does not know (the set is open: bounded evidence keeps an obligation's
original reason, and some reasons are built from template text) maps to
``bound: "unclassified"`` and is still listed: an unknown reason never hides
a source. Read failures are reported by the existing read-failure fields and
are not repeated here.

Every identifier passes the shared credential screen (``untrusted_text``)
and the strict sanitizer. An entry whose source identity is withheld cannot
be named; it is counted in ``withheld`` and the caller reports it.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Any, Iterable

from ..sanitization import sanitize_untrusted_data
from ..untrusted_text import screen
from .models import (
    EVIDENCE_BOUND_REASONS,
    EVIDENCE_VALUE_BOUND_REASON,
    LOSS_AGGREGATE,
    LOSS_SANITIZED,
    LOSS_VALUE,
)

MAX_BOUNDED_SOURCES = 50
# Distinct (source, reason) pairs kept from one script document (scripts are
# not in the shared obligation ledger; HAMCP-226 keeps one coverage-failure
# terminal per pair, so the named-source total is exact: review 1, M3).
MAX_SCRIPT_BOUNDED_OBLIGATIONS = 1_000
UNCLASSIFIED = "unclassified"
# Reported by the read-failure fields of each output, not as bound overruns.
READ_FAILURE_REASON_CODES = frozenset(
    {
        "automation_id_missing",
        "automation_config_invalid",
        "automation_config_unreadable",
        "loaded_config_unavailable",
        "pending_write_unreconciled",
        "blueprint_source_unavailable",
        "blueprint_parser_unavailable",
        "blueprint_source_invalid",
    }
)


@dataclass(frozen=True)
class BoundedSources:
    entries: tuple[dict[str, Any], ...]
    omitted: int
    withheld: int
    total: int
    # HAMCP-308: pairs (listed, omitted or withheld) whose loss was
    # sanitization, not a size bound. Used for the warnings only.
    sanitized: int = 0

    def public(self) -> dict[str, Any]:
        return {
            "bounded_sources": [dict(item) for item in self.entries],
            "bounded_sources_omitted": self.omitted,
            "bounded_sources_withheld": self.withheld,
            "bounded_source_total": self.total,
        }


EMPTY = BoundedSources((), 0, 0, 0)


@lru_cache(maxsize=1)
def bound_table() -> dict[str, tuple[str, int]]:
    """``reason_code`` to ``(constant name, value)`` for every fixed bound."""

    from ..dashboard_analysis import contracts as d
    from . import extraction as e
    from . import global_sources as g
    from . import index as i
    from . import models as m
    from . import obligation_ledger as o
    from . import provider as p
    from . import yaml_sources as y

    def bound(module, name):
        return name, int(getattr(module, name))

    return {
        "template_source_limit_exceeded": bound(o, "MAX_TEMPLATE_SOURCE_CHARS"),
        "template_ast_node_limit_exceeded": bound(o, "MAX_TEMPLATE_AST_NODES"),
        "template_work_limit_exceeded": bound(o, "MAX_TEMPLATE_WORK_UNITS"),
        "template_depth_limit_exceeded": bound(o, "MAX_TEMPLATE_DEPTH"),
        "template_obligation_limit_exceeded": bound(o, "MAX_TEMPLATE_OBLIGATIONS"),
        "template_scope_limit_exceeded": bound(o, "MAX_TEMPLATE_SCOPES"),
        "template_macro_capture_limit_exceeded": bound(o, "MAX_TEMPLATE_MACRO_CAPTURES"),
        "template_namespace_limit_exceeded": bound(o, "MAX_TEMPLATE_BINDINGS"),
        "template_macro_limit_exceeded": bound(o, "MAX_TEMPLATE_BINDINGS"),
        "template_binding_limit_exceeded": bound(o, "MAX_TEMPLATE_BINDINGS"),
        "template_macro_argument_limit_exceeded": bound(o, "MAX_TEMPLATE_CANDIDATES"),
        "template_value_container_limit_exceeded": bound(o, "MAX_TEMPLATE_CANDIDATES"),
        "entity_candidate_limit_exceeded": bound(o, "MAX_TEMPLATE_CANDIDATES"),
        "obligation_evidence_limit_exceeded": bound(o, "MAX_TEMPLATE_CANDIDATES"),
        "literal_label_candidate_union_limit_exceeded": bound(o, "MAX_TEMPLATE_CANDIDATES"),
        "expand_candidate_limit_exceeded": bound(o, "MAX_TEMPLATE_CANDIDATES"),
        "external_template_reference_limit_exceeded": bound(o, "MAX_TEMPLATE_EXTERNAL_REFERENCES"),
        "template_abstract_value_limit_exceeded": bound(o, "MAX_TEMPLATE_ABSTRACT_VALUE_UNITS"),
        "template_attribute_path_limit_exceeded": bound(o, "MAX_TEMPLATE_VALUE_DEPTH"),
        "configuration_context_value_limit_exceeded": bound(o, "MAX_TEMPLATE_VALUE_DEPTH"),
        "configuration_obligation_limit_exceeded": bound(e, "MAX_DOCUMENT_OBLIGATIONS"),
        "configuration_structure_limit_exceeded": bound(e, "MAX_CONFIGURATION_NODES"),
        "configuration_fingerprint_limit_exceeded": bound(e, "MAX_CONFIGURATION_NODES"),
        "configuration_context_evidence_limit_exceeded": bound(e, "MAX_CONTEXT_ENTITY_IDS"),
        "configuration_entity_candidate_limit_exceeded": bound(e, "MAX_CONTEXT_ENTITY_IDS"),
        "state_changed_entity_filter_limit_exceeded": bound(e, "MAX_CONTEXT_ENTITY_IDS"),
        "call_service_entity_filter_limit_exceeded": bound(e, "MAX_CONTEXT_ENTITY_IDS"),
        "event_type_selector_limit_exceeded": bound(e, "MAX_EVENT_SELECTOR_VALUES"),
        "call_service_selector_limit_exceeded": bound(e, "MAX_EVENT_SELECTOR_VALUES"),
        "expand_resolution_entity_limit_exceeded": bound(e, "MAX_EXPAND_RESOLUTION_ENTITIES"),
        "expand_resolution_depth_limit_exceeded": bound(e, "MAX_EXPAND_RESOLUTION_DEPTH"),
        "expand_state_inventory_limit_exceeded": bound(e, "MAX_EXPAND_SNAPSHOT_ENTITIES"),
        "expand_membership_limit_exceeded": bound(e, "MAX_EXPAND_MEMBERS_PER_ENTITY"),
        "automation_inventory_limit_exceeded": bound(p, "MAX_AUTOMATION_SOURCES"),
        "blueprint_input_resolution_limit_exceeded": bound(p, "MAX_BLUEPRINT_RESOLUTION_NODES"),
        "blueprint_source_limit_exceeded": bound(p, "MAX_BLUEPRINT_SOURCE_BYTES"),
        "dependency_obligation_index_overflow": bound(i, "MAX_DEPENDENCY_OBLIGATIONS"),
        # HAMCP-227: scene, group and dashboard diagnostic partition.
        "scene_member_limit_exceeded": bound(g, "MAX_MEMBERS_PER_SOURCE"),
        "group_member_limit_exceeded": bound(g, "MAX_MEMBERS_PER_SOURCE"),
        "scene_finding_limit_exceeded": bound(g, "MAX_MEMBERSHIP_FINDINGS"),
        "group_finding_limit_exceeded": bound(g, "MAX_MEMBERSHIP_FINDINGS"),
        "scene_inventory_limit_exceeded": bound(g, "MAX_SCENE_SOURCES"),
        "group_inventory_limit_exceeded": bound(g, "MAX_GROUP_SOURCES"),
        "dashboard_inventory_limit_exceeded": bound(g, "MAX_DEPENDENCY_DASHBOARDS"),
        "dashboard_finding_limit_exceeded": bound(g, "MAX_DASHBOARD_FINDINGS"),
        "dashboard_projection_limit_exceeded": bound(d, "ITEMS"),
        "dashboard_document_limit_exceeded": bound(d, "DASHBOARD_BYTES"),
        "dashboard_scan_budget_exhausted": bound(g, "DASHBOARD_SCAN_SECONDS"),
        # HAMCP-264: YAML template and script sources (dependency_index purpose).
        "yaml_template_source_limit_exceeded": bound(y, "MAX_YAML_TEMPLATE_SOURCES"),
        "yaml_script_source_limit_exceeded": bound(y, "MAX_YAML_SCRIPT_SOURCES"),
        "yaml_finding_limit_exceeded": bound(y, "MAX_YAML_FINDINGS"),
        # HAMCP-609: an obligation whose own evidence outgrew its bound keeps
        # its original reason; it reports the bound that fired under these.
        "obligation_value_limit_exceeded": bound(m, "MAX_OBLIGATION_VALUE_BYTES"),
        "obligation_exact_aggregate_limit_exceeded": bound(m, "MAX_OBLIGATION_EXACT_AGGREGATE_BYTES"),
        "obligation_selector_aggregate_limit_exceeded": bound(m, "MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES"),
        "obligation_context_aggregate_limit_exceeded": bound(m, "MAX_OBLIGATION_CONTEXT_AGGREGATE_BYTES"),
        "obligation_domain_aggregate_limit_exceeded": bound(m, "MAX_OBLIGATION_DOMAIN_AGGREGATE_BYTES"),
    }


def bound_for(reason_code: str) -> tuple[str, int | None]:
    """``(bound, bound_value)``; an unknown code is ``unclassified``."""

    return bound_table().get(reason_code, (UNCLASSIFIED, None))


def coverage_failure(item: Any) -> bool:
    return bool(
        getattr(item, "coverage_failure_authority", False)
        or getattr(item, "outcome", None) == "coverage_failure"
    )


def bounded_source_entries(
    obligations: Iterable[Any],
    *,
    known_secrets: tuple[str, ...] = (),
    source_types: Iterable[str] | None = None,
) -> BoundedSources:
    """The over-bound sources among ``obligations``, at most ``MAX_BOUNDED_SOURCES``.

    One entry per source and reason code, in ``(source_type, source_id,
    source_entity_id, reason_code)`` order. ``total`` counts every entry
    before the bound; ``omitted`` those past it; ``withheld`` the entries
    whose source identity the screen withheld (never listed).
    """

    wanted = set(source_types) if source_types is not None else None
    # Per pair, each obligation's (cause, original reason), so the cause and
    # the extraction reason reported always describe one obligation.
    keys: dict[tuple[str, str, str, str], set] = {}
    for item in obligations:
        if not coverage_failure(item):
            continue
        original = str(getattr(item, "reason_code", "") or "")
        if original in READ_FAILURE_REASON_CODES:
            continue
        reason = _reported_reason(item, original)
        source_type = str(getattr(item, "source_type", "") or "unknown")
        if wanted is not None and source_type not in wanted:
            continue
        key = (
            source_type,
            str(getattr(item, "source_id", "") or ""),
            str(getattr(item, "source_entity_id", "") or ""),
            reason,
        )
        keys.setdefault(key, set()).add((_evidence_cause(item, original), original))
    entries: list[dict[str, Any]] = []
    withheld = 0
    sanitized = 0
    for key in sorted(keys):
        source_type, source_id, source_entity_id, reason = key
        cause, extraction = min(keys[key], key=_pair_order)
        if cause is not None and cause[1] == LOSS_SANITIZED:
            sanitized += 1
        entry = _entry(
            source_type, source_id, source_entity_id, reason, known_secrets,
            cause=cause, extraction=extraction,
        )
        if entry is None:
            withheld += 1
            continue
        entries.append(entry)
    listed = tuple(entries[:MAX_BOUNDED_SOURCES])
    return BoundedSources(
        listed, len(entries) - len(listed), withheld, len(entries) + withheld,
        sanitized,
    )


def _evidence_cause(item: Any, original: str) -> tuple[str, str, int | None] | None:
    """The obligation's own evidence loss, when its own reason names no bound.

    A reason the table knows already names the bound that failed coverage,
    so a loss of evidence beside it is not reported as the cause.
    """

    cause = getattr(item, "evidence_bound_cause", None)
    if original in bound_table() or not isinstance(cause, tuple) or len(cause) != 3:
        return None
    field, kind, observed = cause
    if field not in EVIDENCE_BOUND_REASONS or kind not in _CAUSE_KINDS:
        return None
    if kind == LOSS_SANITIZED or isinstance(observed, bool) or not isinstance(observed, int):
        observed = None
    return field, kind, observed


_FIELDS = tuple(EVIDENCE_BOUND_REASONS)
_CAUSE_KINDS = (LOSS_VALUE, LOSS_AGGREGATE, LOSS_SANITIZED)


def _cause_order(cause: tuple[str, str, int | None]) -> tuple[int, int, int]:
    field, kind, observed = cause
    return _FIELDS.index(field), _CAUSE_KINDS.index(kind), observed or 0


def _pair_order(pair: tuple[tuple[str, str, int | None] | None, str]) -> tuple:
    """An obligation with a cause first, then the cause order, then the reason."""

    cause, original = pair
    return (cause is None, _cause_order(cause) if cause is not None else (), original)


def _public_cause(cause: tuple[str, str, int | None] | None) -> dict[str, Any] | None:
    if cause is None:
        return None
    field, kind, observed = cause
    if kind == LOSS_SANITIZED:
        # Sanitization replaced the value whole; it is not a bound.
        constant, value, observed = None, None, None
    else:
        constant, value = bound_for(
            EVIDENCE_VALUE_BOUND_REASON if kind == LOSS_VALUE
            else EVIDENCE_BOUND_REASONS[field]
        )
    return {
        "field": field,
        "kind": kind,
        "constant": constant,
        "bound_value": value,
        "observed_bytes": observed,
    }


def _reported_reason(item: Any, reason: str) -> str:
    """The obligation's own reason, or the evidence bound that fired.

    Bounded evidence keeps the obligation's original reason, which often names
    no bound (HAMCP-609). A reason the table already knows is left alone.
    """

    named = getattr(item, "evidence_bound", None)
    if isinstance(named, str) and named and reason not in bound_table():
        return named
    return reason


def _entry(
    source_type, source_id, source_entity_id, reason, known_secrets,
    *, cause=None, extraction="",
):
    for value in (source_type, source_id, source_entity_id):
        if value and not _shown(value, known_secrets):
            return None
    if not source_id:
        return None
    bound, bound_value = bound_for(reason)
    if not reason or not _shown(reason, known_secrets):
        # A reason built from template text cannot be shown; the source still is.
        reason, bound, bound_value = UNCLASSIFIED, UNCLASSIFIED, None
    return {
        "source_type": source_type,
        "source_id": source_id,
        "source_entity_id": source_entity_id or None,
        "reason_code": reason,
        "bound": bound,
        "bound_value": bound_value,
        "bound_cause": _public_cause(cause),
        "extraction_reason": (
            extraction
            if extraction and _shown(extraction, known_secrets)
            else UNCLASSIFIED
        ),
    }


def _shown(value: str, known_secrets: tuple[str, ...]) -> bool:
    if len(value) > 256 or screen(value, known_secrets) is not None:
        return False
    safe = sanitize_untrusted_data(
        value, known_secrets=known_secrets, max_string=256
    )
    return not (
        safe.failed_closed
        or safe.redacted_field_count
        or safe.truncated_field_count
        or safe.value != value
    )


def screening_warnings(bounded: BoundedSources, screened_text: int = 0) -> list[str]:
    """The fixed warnings for named bound overruns and withheld text."""

    warnings = []
    sized = bounded.total - bounded.sanitized
    if sized:
        warnings.append(
            f"{sized} source/reason pair(s) exceeded dependency-analysis bounds and could not be ruled out; see bounded_sources."
        )
    if bounded.sanitized:
        warnings.append(
            f"{bounded.sanitized} source/reason pair(s) lost dependency evidence to sanitization (no size bound) and could not be ruled out; see bounded_sources."
        )
    if bounded.omitted:
        warnings.append(
            f"{bounded.omitted} bounded source entr(ies) were omitted after the first {MAX_BOUNDED_SOURCES}."
        )
    if bounded.withheld:
        warnings.append(
            f"{bounded.withheld} bounded source(s) could not be named: the credential screen withheld their identifier."
        )
    if screened_text:
        warnings.append(
            f"{screened_text} text field(s) were withheld whole by the credential screen."
        )
    return warnings


AVAILABILITY_STATES = ("available", "unavailable", "unknown", "absent")
_LAST_CHANGED = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})"
)


def availability(state: Any) -> str:
    """Availability from a state value; ``None`` (no state entry) is ``absent``.

    Home Assistant's ``STATE_UNAVAILABLE`` and ``STATE_UNKNOWN`` are the
    literal strings ``unavailable`` and ``unknown``; any other value is an
    available state.
    """

    if state is None:
        return "absent"
    value = str(state)
    return value if value in {"unavailable", "unknown"} else "available"


def last_changed(value: Any) -> str | None:
    """``last_changed`` only when it is an ISO 8601 timestamp, else ``None``."""

    text = str(value or "")
    return text if _LAST_CHANGED.fullmatch(text) else None


def target_availability(metadata: dict[str, Any]) -> dict[str, Any]:
    """``{state, last_changed}`` for the analysed entity's dependency metadata."""

    if not metadata.get("entity_exists"):
        return {"state": "absent", "last_changed": None}
    return {
        "state": availability(metadata.get("state")),
        "last_changed": last_changed(metadata.get("last_changed")),
    }
