"""Bounded dependency graph, source coverage, and index snapshot models."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Any, Iterator, TYPE_CHECKING

if TYPE_CHECKING:
    from .extraction import ExpandSnapshotEvidence
    from .global_sources import GlobalSourceDiagnostics
    from .script_sources import ScriptDiagnostics

from ..request_context import current_telemetry
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from .semantic_registry import ReviewedCoreSemantics


SOURCE_TYPES = ("automation", "blueprint", "script", "scene", "group", "template", "dashboard")
COMPLETENESS_VALUES = {"complete", "partial", "unavailable", "unsupported", "not_requested"}
OBLIGATION_OUTCOMES = frozenset(
    {
        "exact_dependency",
        "proven_target_exclusion",
        "proven_dependency_neutral",
        "bounded_semantic_opaque",
        "coverage_failure",
    }
)
OBLIGATION_LEDGER_MODEL = "whole-template-obligation-ledger-v1"
LABEL_SELECTOR_AUTHORITY_MODEL = "label-selector-authority-v1"
LABEL_SELECTOR_DIAGNOSTIC_MODEL = "label-selector-authority-diagnostic-v1"
TARGET_SELECTOR_SCOPES = frozenset(
    {
        "closed_finite_candidates",
        "closed_entity_domains",
        "dependency_neutral",
        "target_capable",
        "coverage_failure",
    }
)
# Selector evidence is derived from configuration and template literals, so a
# single value can be arbitrarily long and can carry secret-bearing material.
# Every obligation is bounded per value and in aggregate before it exists, and
# an oversized or sanitized value is replaced by a deterministic digest so
# drift is still detectable without persisting the original bytes.
MAX_OBLIGATION_VALUE_BYTES = 128
MAX_OBLIGATION_EXACT_AGGREGATE_BYTES = 8_192
MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES = 2_048
MAX_OBLIGATION_DOMAIN_AGGREGATE_BYTES = 1_024
MAX_OBLIGATION_CONTEXT_AGGREGATE_BYTES = 1_024
MAX_OBLIGATION_TEXT_BYTES = 256


# HAMCP-191 D4: the identity record for strings extraction bounds. A
# dependency index build binds one registry for the snapshot it publishes, so
# a later analysis re-scan keeps Engineering's own truncation suffix and
# markers by object identity; outside a build, extraction uses the current
# request's registry. Equal text from anywhere else is scanned and collides.
_SANITIZER_REGISTRY: ContextVar[ReferenceMarkerRegistry | None] = ContextVar(
    "dependency_sanitizer_registry", default=None
)


@contextmanager
def bind_sanitizer_registry(
    registry: ReferenceMarkerRegistry,
) -> Iterator[ReferenceMarkerRegistry]:
    token = _SANITIZER_REGISTRY.set(registry)
    try:
        yield registry
    finally:
        _SANITIZER_REGISTRY.reset(token)


def extraction_registry() -> ReferenceMarkerRegistry | None:
    registry = _SANITIZER_REGISTRY.get()
    if registry is not None:
        return registry
    telemetry = current_telemetry()
    return telemetry.sanitizer_registry if telemetry is not None else None


def _evidence_digest(value: str) -> str:
    """Return a deterministic stand-in that preserves drift detection."""

    encoded = value.encode("utf-8", errors="replace")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()[:32]


# HAMCP-609 C3: what made a list lose target-specific detail. ``value`` and
# ``aggregate`` are the two fixed bounds; ``sanitized`` is a secret-bearing
# value replaced whole, which is not a bound and is never named as one.
LOSS_VALUE = "value"
LOSS_AGGREGATE = "aggregate"
LOSS_SANITIZED = "sanitized"


def _bounded_evidence_loss(
    values: tuple[str, ...] | list[str],
    *,
    aggregate_bytes: int,
) -> tuple[tuple[str, ...], str | None, int | None]:
    """``_bounded_evidence_values`` naming the first loss: value, aggregate or sanitized.

    HAMCP-308: the third item is the byte count that tripped a size bound
    (the original value's size, or the total the field would have reached),
    and ``None`` for a sanitized or no loss.
    """

    retained: list[str] = []
    total = 0
    loss: str | None = None
    observed: int | None = None
    dropped: list[str] = []
    for index, value in enumerate(values):
        original = value if isinstance(value, str) else str(value)
        safe = sanitize_untrusted_data(
            original, registry=extraction_registry()
        ).value
        if not isinstance(safe, str) or safe != original:
            safe = _evidence_digest(original)
            loss = loss or LOSS_SANITIZED
        if len(safe.encode("utf-8")) > MAX_OBLIGATION_VALUE_BYTES:
            if loss in (None, LOSS_SANITIZED):
                loss, observed = LOSS_VALUE, len(safe.encode("utf-8"))
            safe = _evidence_digest(original)
        encoded = len(safe.encode("utf-8"))
        if total + encoded > aggregate_bytes:
            dropped = [
                item if isinstance(item, str) else str(item)
                for item in list(values)[index:]
            ]
            if loss in (None, LOSS_SANITIZED):
                loss, observed = LOSS_AGGREGATE, total + encoded
            break
        total += encoded
        retained.append(safe)
    if dropped:
        # One terminal digest keeps the dropped set observable for drift
        # detection instead of letting truncation look like absence.
        retained.append("omitted:" + _evidence_digest("\x1f".join(dropped)))
    return tuple(retained), loss, observed


def _bounded_evidence_text(value: str | None) -> tuple[str | None, bool]:
    """Bound and sanitize one optional evidence string."""

    if value is None:
        return None, False
    original = value if isinstance(value, str) else str(value)
    safe = sanitize_untrusted_data(original, registry=extraction_registry()).value
    if not isinstance(safe, str) or safe != original:
        return _evidence_digest(original), True
    if len(safe.encode("utf-8")) > MAX_OBLIGATION_TEXT_BYTES:
        return _evidence_digest(original), True
    return safe, False


_PATH_CONTEXT_PREFIX = "configuration_path:"


def _digest_own_path_context(
    values: tuple[str, ...] | list[str],
    config_path: str,
) -> tuple[tuple[str, ...], bool]:
    """Digest an over-bound copy of the obligation's own location.

    HAMCP-609: a ``configuration_path:`` context value that repeats this
    obligation's ``config_path`` names no selector, and the full path stays in
    ``config_path`` (which is not bounded here), so digesting the copy loses no
    target-specific detail. Only that exact copy, when it exceeds the
    per-value bound and the sanitizer leaves it unchanged, is replaced. A
    sanitizer-altered path, a path that is not this obligation's own and any
    other over-bound context value are left for the bounding below, so their
    loss still fails closed. An in-bound copy is never touched, so an exact
    obligation keeps its fingerprint.
    """

    if not isinstance(config_path, str):
        return tuple(values), False
    label = _PATH_CONTEXT_PREFIX + config_path
    retained: list[str] = []
    digested = False
    for value in values:
        if (
            isinstance(value, str)
            and value == label
            and len(value.encode("utf-8")) > MAX_OBLIGATION_VALUE_BYTES
        ):
            safe = sanitize_untrusted_data(
                value, registry=extraction_registry()
            ).value
            if isinstance(safe, str) and safe == value:
                retained.append(_PATH_CONTEXT_PREFIX + _evidence_digest(value))
                digested = True
                continue
        retained.append(value)
    return tuple(retained), digested


def _evidence_bound_reason(
    losses: tuple[tuple[str, str | None], ...],
) -> str | None:
    """The reason naming the first bound that fired, or ``None``.

    A sanitized value is replaced whole but is not a bound, so it names none.
    """

    for name, loss in losses:
        if loss == LOSS_VALUE:
            return EVIDENCE_VALUE_BOUND_REASON
        if loss == LOSS_AGGREGATE:
            return EVIDENCE_BOUND_REASONS[name]
    return None


def _evidence_bound_cause(
    losses: tuple[tuple[str, str | None, int | None], ...],
) -> tuple[str, str, int | None] | None:
    """HAMCP-308: ``(field, kind, observed bytes)`` for the loss that failed coverage.

    The size loss ``_evidence_bound_reason`` names (the first field in order
    with a value or aggregate loss), else the first sanitized field, which
    has no bound and no byte count.
    """

    for name, loss, observed in losses:
        if loss in (LOSS_VALUE, LOSS_AGGREGATE):
            return name, loss, observed
    for name, loss, _observed in losses:
        if loss == LOSS_SANITIZED:
            return name, loss, None
    return None


# HAMCP-609 C3: the ``reason_code`` an over-bound obligation reports in
# ``bounded_sources`` when its own reason names no bound. ``bound_table()``
# maps each to the constant it enforces.
EVIDENCE_BOUND_REASONS = {
    "exact_entity_ids": "obligation_exact_aggregate_limit_exceeded",
    "literal_selectors": "obligation_selector_aggregate_limit_exceeded",
    "context_provenance": "obligation_context_aggregate_limit_exceeded",
    "possible_entity_domains": "obligation_domain_aggregate_limit_exceeded",
}
EVIDENCE_VALUE_BOUND_REASON = "obligation_value_limit_exceeded"


@dataclass(frozen=True)
class DependencyObligation:
    """One terminal whole-template dependency-analysis obligation.

    The index stores target-independent terminals.  An exact finite candidate
    set is projected as ``exact_dependency`` for a matching helper and as
    ``proven_target_exclusion`` for a non-member by the helper-risk service.
    Raw template bodies are never persisted.
    """

    evidence_id: str
    source_type: str
    source_id: str
    config_path: str
    relation: str
    outcome: str
    obligation_kind: str
    reason_code: str
    semantic_category: str
    semantic_registry_version: str
    semantic_registry_fingerprint: str
    expression_fingerprint: str
    configuration_fingerprint: str
    exact_entity_ids: tuple[str, ...] = ()
    possible_entity_domains: tuple[str, ...] | None = None
    literal_selectors: tuple[str, ...] = ()
    source_entity_id: str | None = None
    source_name: str | None = None
    source_state: str | None = None
    external_template_name: str | None = None
    context_provenance: tuple[str, ...] = ()
    limit_exceeded: bool = False
    lock_projection: str = "none"
    # Target-independent proof describing the complete selector universe for
    # this obligation.  This is deliberately separate from ``outcome``:
    # value/effect semantics can be opaque while the analyzer still proves
    # that the operation cannot select a particular helper.  ``None`` exists
    # only as a constructor compatibility default and is normalized here.
    target_selector_scope: str | None = None
    # Set when bounding or sanitization replaced or dropped evidence, so a
    # reader can distinguish "no such value" from "value not retained".
    evidence_bounded: bool = False
    # Derived while binding, never constructor input and never fingerprinted:
    # the own-location context copy was digested without losing detail
    # (HAMCP-609), and the bound that turned the obligation into a coverage
    # failure (HAMCP-609 C3), or ``None`` when none did or the loss was a
    # sanitized value rather than a bound.
    context_digested: bool = field(default=False, init=False)
    evidence_bound: str | None = field(default=None, init=False)
    # HAMCP-308: ``(field, kind, observed bytes)`` of the loss that made the
    # obligation a coverage failure; derived, never fingerprinted and never
    # governance approval material.
    evidence_bound_cause: tuple[str, str, int | None] | None = field(
        default=None, init=False
    )

    @property
    def coverage_failure_authority(self) -> bool:
        """Return whether any terminal field carries failure authority."""

        return bool(
            self.outcome == "coverage_failure"
            or self.limit_exceeded
            or self.lock_projection == "coverage_failure"
            or self.target_selector_scope == "coverage_failure"
        )

    def _normalize_coverage_failure_authority(self) -> None:
        """Make failure authority monotonic across every projection field."""

        if not self.coverage_failure_authority:
            return
        object.__setattr__(self, "outcome", "coverage_failure")
        object.__setattr__(
            self, "target_selector_scope", "coverage_failure"
        )
        object.__setattr__(self, "lock_projection", "coverage_failure")

    def __post_init__(self) -> None:
        if self.outcome not in OBLIGATION_OUTCOMES:
            raise ValueError("dependency obligation outcome is invalid")
        if self.lock_projection not in {
            "none",
            "exact",
            "conservative",
            "coverage_failure",
        }:
            raise ValueError("dependency obligation lock projection is invalid")
        self._normalize_coverage_failure_authority()
        scope = self.target_selector_scope
        if scope is None:
            if self.outcome == "proven_dependency_neutral":
                scope = "dependency_neutral"
            elif self.outcome == "proven_target_exclusion":
                scope = (
                    "closed_entity_domains"
                    if self.possible_entity_domains is not None
                    else "closed_finite_candidates"
                )
            elif self.outcome == "exact_dependency":
                scope = (
                    "closed_finite_candidates"
                    if self.exact_entity_ids
                    else "closed_entity_domains"
                    if self.possible_entity_domains is not None
                    else "target_capable"
                )
            else:
                scope = "target_capable"
            object.__setattr__(self, "target_selector_scope", scope)
        if scope not in TARGET_SELECTOR_SCOPES:
            raise ValueError("dependency obligation target scope is invalid")
        self._bind_bounded_evidence()
        # Bounding and sanitization can introduce failure authority after the
        # initial constructor normalization. Reapply the same canonical rule
        # so no retained exact prefix can restore actionability.
        self._normalize_coverage_failure_authority()

    def _bind_bounded_evidence(self) -> None:
        """Bound and sanitize evidence, classifying conservatively on loss.

        Bounding happens here so that no obligation can exist with unbounded
        or secret-bearing selector evidence, whichever module created it.
        Losing target-specific detail removes the basis for an exact or
        proven-exclusion claim, so the obligation is reclassified rather than
        silently truncated.
        """

        own_path_context, context_digested = _digest_own_path_context(
            self.context_provenance, self.config_path
        )
        exact, exact_loss, exact_bytes = _bounded_evidence_loss(
            self.exact_entity_ids,
            aggregate_bytes=MAX_OBLIGATION_EXACT_AGGREGATE_BYTES,
        )
        selectors, selector_loss, selector_bytes = _bounded_evidence_loss(
            self.literal_selectors,
            aggregate_bytes=MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES,
        )
        context, context_loss, context_bytes = _bounded_evidence_loss(
            own_path_context,
            aggregate_bytes=MAX_OBLIGATION_CONTEXT_AGGREGATE_BYTES,
        )
        if self.possible_entity_domains is None:
            domains: tuple[str, ...] | None = None
            domain_loss = None
            domain_bytes = None
        else:
            domains, domain_loss, domain_bytes = _bounded_evidence_loss(
                self.possible_entity_domains,
                aggregate_bytes=MAX_OBLIGATION_DOMAIN_AGGREGATE_BYTES,
            )
        exact_lost = exact_loss is not None
        selector_lost = selector_loss is not None
        context_lost = context_loss is not None
        domain_lost = domain_loss is not None
        external, external_lost = _bounded_evidence_text(
            self.external_template_name
        )
        source_name, name_lost = _bounded_evidence_text(self.source_name)
        source_state, state_lost = _bounded_evidence_text(self.source_state)
        object.__setattr__(self, "context_digested", context_digested)
        object.__setattr__(self, "exact_entity_ids", exact)
        object.__setattr__(self, "literal_selectors", selectors)
        object.__setattr__(self, "context_provenance", context)
        object.__setattr__(self, "possible_entity_domains", domains)
        object.__setattr__(self, "external_template_name", external)
        object.__setattr__(self, "source_name", source_name)
        object.__setattr__(self, "source_state", source_state)
        bounded = any(
            (
                exact_lost,
                selector_lost,
                context_lost,
                domain_lost,
                external_lost,
                name_lost,
                state_lost,
            )
        )
        if not bounded:
            return
        object.__setattr__(self, "evidence_bounded", True)
        # Target-specific detail is what an exact terminal or a proven
        # exclusion rests on. Without it the obligation is coverage-failed;
        # retained prefixes remain diagnostic and cannot narrow its lock.
        target_detail_lost = bool(
            exact_lost or selector_lost or domain_lost or context_lost
        )
        if target_detail_lost:
            object.__setattr__(
                self,
                "evidence_bound",
                _evidence_bound_reason(
                    (
                        ("exact_entity_ids", exact_loss),
                        ("literal_selectors", selector_loss),
                        ("context_provenance", context_loss),
                        ("possible_entity_domains", domain_loss),
                    )
                ),
            )
            object.__setattr__(
                self,
                "evidence_bound_cause",
                _evidence_bound_cause(
                    (
                        ("exact_entity_ids", exact_loss, exact_bytes),
                        ("literal_selectors", selector_loss, selector_bytes),
                        ("context_provenance", context_loss, context_bytes),
                        ("possible_entity_domains", domain_loss, domain_bytes),
                    )
                ),
            )
            object.__setattr__(self, "limit_exceeded", True)
            object.__setattr__(self, "outcome", "coverage_failure")
            object.__setattr__(
                self, "target_selector_scope", "coverage_failure"
            )
            object.__setattr__(
                self, "lock_projection", "coverage_failure"
            )


@dataclass(frozen=True)
class DependencyFinding:
    evidence_id: str
    target_entity_id: str
    source_type: str
    source_id: str
    source_entity_id: str | None
    source_name: str | None
    relation: str
    config_path: str
    direct: bool = True
    depth: int = 1
    confidence: str = "exact"
    match_type: str = "structured_exact"
    blueprint_path: str | None = None
    blueprint_input: str | None = None
    source_state: str | None = None
    evidence_summary: str = "Exact structured entity reference."
    excerpt: str | None = None
    evidence_path: tuple[str, ...] = ()

    def public(self, *, include_excerpt: bool = False) -> dict[str, Any]:
        value = asdict(self)
        value.pop("target_entity_id", None)
        if not include_excerpt:
            value.pop("excerpt", None)
        value["evidence_path"] = list(self.evidence_path)
        return {key: item for key, item in value.items() if item is not None and item != ()}


@dataclass(frozen=True)
class DynamicReference:
    evidence_id: str
    source_type: str
    source_id: str
    config_path: str
    warning: str
    excerpt: str | None = None
    source_entity_id: str | None = None
    source_name: str | None = None
    source_state: str | None = None
    possible_entity_domains: tuple[str, ...] | None = None
    possible_entity_ids: tuple[str, ...] = ()
    literal_label_selectors: tuple[str, ...] = ()
    candidate_resolution_kind: str = "unresolved"
    candidate_resolution_complete: bool = False
    candidate_resolution_limit_exceeded: bool = False


@dataclass(frozen=True)
class AutomationReadFailure:
    """Bounded identity for an automation whose configuration was unreadable."""

    source_id: str
    source_entity_id: str | None
    reason_code: str


@dataclass(frozen=True)
class AutomationActionRiskProfile:
    """Bounded normalized action consequence for one automation source."""

    source_id: str
    source_entity_id: str | None
    risk_level: str
    physical_consequence: str
    complete: bool
    truncated: bool
    action_domains: tuple[str, ...]
    services: tuple[str, ...]
    reason_codes: tuple[str, ...]
    effect_projection_model: str
    effect_targets: tuple[str, ...]
    effect_data: tuple[str, ...]
    effect_structure_fingerprint: str
    effect_projection_fingerprint: str
    effect_projection_clipped: bool
    evidence_fingerprint: str
    analysis_complete: bool = True
    semantic_complete: bool = True
    presentation_truncated: bool = False
    processing_limit_exceeded: bool = False
    processing_limit_reason: str | None = None
    processing_observed_action_step_count: int = 0
    processing_action_step_limit: int = 0
    processing_action_depth_limit: int = 0
    processing_observed_effect_node_count: int = 0
    processing_effect_node_limit: int = 0
    processing_effect_depth_limit: int = 0
    processing_overflow_fingerprint: str | None = None
    action_domain_count: int = 0
    action_domains_fingerprint: str = ""
    service_count: int = 0
    services_fingerprint: str = ""
    reason_code_count: int = 0
    reason_codes_fingerprint: str = ""
    effect_target_count: int = 0
    effect_targets_fingerprint: str = ""
    effect_data_count: int = 0
    effect_data_fingerprint: str = ""


@dataclass
class SourceCoverageItem:
    source_type: str
    provider: str
    provider_capability: str
    completeness: str
    evidence_count: int = 0
    failed_item_count: int = 0
    warnings: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    fallback_occurred: bool = False
    policy: str | None = None
    index_build_duration_ms: float | None = None
    cached_provenance: bool = False
    # The legacy finding/dynamic-reference projections remain public
    # compatibility evidence and may be truncated independently of the
    # authoritative obligation ledger.  Keep the two coverage contracts
    # explicit so helper governance never mistakes compatibility-payload
    # truncation for lost ledger evidence (or the reverse).
    obligation_ledger_completeness: str | None = None
    obligation_ledger_failed_item_count: int = 0

    def public(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "provider": self.provider,
            "provider_capability": self.provider_capability,
            "completeness": self.completeness,
            "evidence_count": self.evidence_count,
            "failed_item_count": self.failed_item_count,
            "warnings": self.warnings[:10],
            "duration_ms": round(max(0.0, self.duration_ms), 3),
            "index_build_duration_ms": (
                round(max(0.0, self.index_build_duration_ms), 3)
                if self.index_build_duration_ms is not None
                else None
            ),
            "cached_provenance": self.cached_provenance,
            "fallback_occurred": self.fallback_occurred,
            "policy": self.policy,
            "obligation_ledger_completeness": (
                self.obligation_ledger_completeness
            ),
            "obligation_ledger_failed_item_count": max(
                0, int(self.obligation_ledger_failed_item_count)
            ),
        }


@dataclass(frozen=True)
class LabelSelectorAuthorityEvidence:
    """Bounded selector-local authority and anomaly evidence.

    Raw registry bodies and literal selector values never enter the persisted
    projection. The authority fingerprint excludes accepted identical-
    duplicate multiplicity, while the anomaly fingerprint records it for
    diagnosis.
    """

    selector_fingerprint: str
    lookup_mode: str
    resolved_label_fingerprint: str | None
    complete: bool
    failure_reason_codes: tuple[str, ...]
    membership_count: int
    membership_fingerprint: str
    candidate_count: int
    candidate_complete: bool
    entity_inventory_available: bool
    entity_inventory_complete: bool
    label_inventory_available: bool
    label_inventory_complete: bool
    raw_entity_record_count: int
    canonical_unique_record_count: int
    identical_duplicates_collapsed: int
    conflicting_duplicate_count: int
    malformed_relevant_record_count: int
    raw_bound_exceeded: bool
    authority_fingerprint: str
    anomaly_fingerprint: str
    # HAMCP-274: which entity each malformed relevant record names, so a
    # target-scoped reader can tell a record about another entity from one
    # that could be about its target.  A record without a valid entity_id is
    # unattributable.  Additive: neither fingerprint above binds these.
    malformed_record_entity_ids: tuple[str, ...] = ()
    malformed_unattributable_record_count: int = 0


@dataclass(frozen=True)
class ServiceReference:
    """One service call a configuration names, as written.

    ``service`` is the literal ``domain.service`` name, or ``None`` when the
    name cannot be checked: ``reason`` then says why (``dynamic`` for a
    templated name, ``malformed`` for a literal that is not a service name,
    ``ambiguous`` for a step naming more than one of ``action``/``service``).
    A name is never guessed from a template.
    """

    source_type: str
    source_id: str
    source_entity_id: str | None
    config_path: str
    service: str | None
    reason: str | None = None
    #: Which read supplied the document: ``automation``, ``script_reader`` (a
    #: loaded or stored script) or ``yaml``.  A withdrawn read withholds only
    #: its own references.
    origin: str = "automation"


@dataclass(frozen=True)
class ServiceReferences:
    """The service names read from configuration, per source type.

    HAMCP-579: a side field of the dependency snapshot.  It is deliberately
    outside ``snapshot_fingerprint``: a stored approval or cursor binds that
    fingerprint, and adding a service-name check must not move it for a home
    whose configuration did not change.  ``documents`` counts the documents
    walked per source type, so a source type with no count was not checked.
    """

    references: tuple[ServiceReference, ...] = ()
    documents: dict[str, int] = field(default_factory=dict)
    gaps: dict[str, int] = field(default_factory=dict)


#: HAMCP-619: the target kinds a service call reaches entities through.
TARGET_KINDS = ("device", "area", "floor", "label")
#: Registry status values per kind; only ``read`` gives membership.
TARGET_REGISTRY_STATUSES = frozenset({"read", "not_read", "failed", "invalid", "oversized"})


@dataclass(frozen=True)
class TargetStep:
    """One service call's device, area, floor and label targets, as written.

    ``selections`` and ``excludes`` hold literal ``(kind, id)`` pairs, ids
    exactly as written (Core matches them case-sensitively).  ``selections``
    holds only the four target kinds: a literal entity id already has its own
    finding.  ``excludes`` also holds ``("entity", id)``.  ``dynamic`` names
    what could not be read literally (``target_templated``,
    ``data_templated``, ``<kind>_templated``, ``malformed``,
    ``exclude_templated``, ``exclude_malformed``); a value is never rendered
    or guessed.
    """

    source_type: str
    source_id: str
    source_entity_id: str | None
    config_path: str
    selections: tuple[tuple[str, str], ...] = ()
    excludes: tuple[tuple[str, str], ...] = ()
    dynamic: tuple[str, ...] = ()
    #: ``automation`` or ``yaml``, as for ``ServiceReference``.
    origin: str = "automation"
    source_name: str | None = None


@dataclass(frozen=True)
class TargetEntityMember:
    device_id: str | None
    area_id: str | None
    labels: tuple[str, ...]
    hidden: bool
    primary: bool
    disabled: bool


@dataclass(frozen=True)
class TargetDeviceMember:
    area_id: str | None
    parent_device_id: str | None
    labels: tuple[str, ...]


@dataclass(frozen=True)
class TargetAreaMember:
    floor_id: str | None
    labels: tuple[str, ...]


@dataclass(frozen=True)
class TargetMembership:
    """The registry rows Core resolves a target selection with (2026.12.2).

    Built off the event loop from the entity, device, area, floor and label
    registry lists.  Only ids and the fields target resolution reads are kept.
    """

    entities: dict[str, TargetEntityMember] = field(default_factory=dict)
    devices: dict[str, TargetDeviceMember] = field(default_factory=dict)
    areas: dict[str, TargetAreaMember] = field(default_factory=dict)
    floors: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()


@dataclass(frozen=True)
class TargetReferences:
    """HAMCP-619: device, area, floor and label targets, resolved at query time.

    A side field of the dependency snapshot, outside ``snapshot_fingerprint``
    as ``ServiceReferences`` is: membership findings are made per query (E4a
    F), never stored in ``findings``, so a stored approval or cursor does not
    move.  ``registries`` gives each kind's read status (``entity`` too);
    ``by_key`` maps each literal ``(kind, id)`` to the steps selecting it.
    ``fingerprint`` hashes the steps, the statuses and the membership, so a
    query cursor can bind it.
    """

    steps: tuple[TargetStep, ...] = ()
    documents: dict[str, int] = field(default_factory=dict)
    gaps: dict[str, int] = field(default_factory=dict)
    registries: dict[str, str] = field(default_factory=dict)
    membership: TargetMembership = field(default_factory=TargetMembership)
    by_key: dict[tuple[str, str], tuple[int, ...]] = field(default_factory=dict)
    fingerprint: str = ""


@dataclass
class DependencyScanResult:
    findings: list[DependencyFinding]
    dynamic_references: list[DynamicReference]
    target_metadata: dict[str, dict[str, Any]]
    coverage: list[SourceCoverageItem]
    profile: dict[str, Any] = field(default_factory=dict)
    automation_action_profiles: list[AutomationActionRiskProfile] = field(
        default_factory=list
    )
    automation_read_failures: list[AutomationReadFailure] = field(
        default_factory=list
    )
    label_memberships: dict[str, tuple[str, ...]] = field(
        default_factory=dict
    )
    label_membership_fingerprints: dict[str, str] = field(
        default_factory=dict
    )
    label_membership_complete: dict[str, bool] = field(
        default_factory=dict
    )
    label_membership_truncated: tuple[str, ...] = ()
    label_registry_complete: bool = False
    label_selector_authority: dict[
        str, LabelSelectorAuthorityEvidence
    ] = field(default_factory=dict)
    obligations: list[DependencyObligation] = field(default_factory=list)
    obligation_ledger_model: str | None = None
    # The running Home Assistant version observed during this scan, and how
    # that observation went.  The reviewed template semantics are only valid
    # for supported releases, so evidence must carry the version it was
    # produced against rather than leaving it unbound.
    home_assistant_version: str | None = None
    home_assistant_version_status: str = "unavailable"
    semantic_evidence: ReviewedCoreSemantics | None = field(default=None, repr=False, compare=False)
    # Diagnostic-only partition; never consumed by helper execution binding.
    script_diagnostics: ScriptDiagnostics | None = field(default=None, repr=False, compare=False)
    # HAMCP-227: scene, group, template and dashboard diagnostic partition;
    # outside the obligation ledger and the fingerprint like scripts.
    global_sources: GlobalSourceDiagnostics | None = field(default=None, repr=False, compare=False)
    # HAMCP-145: literal input_select state-trigger values for per-option
    # disclosure only.  Never fingerprinted; never dependency authority.
    state_trigger_values: tuple[Any, ...] = field(default=(), repr=False, compare=False)
    # HAMCP-285 R1-H1: the bounded group/zone ``expand`` authority this scan
    # read.  Group-member helpers are held elevated from it; it is never
    # fingerprinted, and absence means membership is unresolved.
    expand_snapshot_evidence: ExpandSnapshotEvidence | None = field(
        default=None, repr=False, compare=False
    )
    # HAMCP-579: service names the configuration calls, for the missing-service
    # check.  Never fingerprinted (see ``ServiceReferences``) and never
    # dependency authority; it is not read by ``entity_dependency_analysis``.
    service_references: ServiceReferences | None = field(
        default=None, repr=False, compare=False
    )
    # HAMCP-619: device, area, floor and label targets and the registry
    # membership they resolve through.  Never fingerprinted (see
    # ``TargetReferences``); it is not read by ``entity_dependency_analysis``.
    target_references: TargetReferences | None = field(
        default=None, repr=False, compare=False
    )


@dataclass
class DependencyIndexSnapshot:
    fingerprint: str
    generation: int
    built_at_monotonic: float
    built_at: str
    findings: tuple[DependencyFinding, ...]
    dynamic_references: tuple[DynamicReference, ...]
    target_metadata: dict[str, dict[str, Any]]
    coverage: tuple[SourceCoverageItem, ...]
    build_duration_ms: float = 0.0
    build_profile: dict[str, Any] = field(default_factory=dict)
    automation_action_profiles: tuple[AutomationActionRiskProfile, ...] = ()
    automation_read_failures: tuple[AutomationReadFailure, ...] = ()
    dynamic_reference_overflow_count: int = 0
    dynamic_reference_overflow_fingerprint: str | None = None
    label_memberships: dict[str, tuple[str, ...]] = field(
        default_factory=dict
    )
    label_membership_fingerprints: dict[str, str] = field(
        default_factory=dict
    )
    label_membership_complete: dict[str, bool] = field(
        default_factory=dict
    )
    label_membership_truncated: tuple[str, ...] = ()
    label_registry_complete: bool = False
    label_selector_authority: dict[
        str, LabelSelectorAuthorityEvidence
    ] = field(default_factory=dict)
    obligations: tuple[DependencyObligation, ...] = ()
    obligation_overflow_count: int = 0
    obligation_overflow_fingerprint: str | None = None
    obligation_ledger_model: str | None = None
    home_assistant_version: str | None = None
    home_assistant_version_status: str = "unavailable"
    # The source-read epoch in force when this snapshot's provider scan began.
    # A governed post-lock refresh is satisfied only by a snapshot whose read
    # began at or after the fence it opened.  It is deliberately excluded from
    # the snapshot fingerprint: it describes when evidence was read, not what
    # the evidence says, and approval binding must not churn on fences.
    source_epoch: int = 0
    semantic_evidence: ReviewedCoreSemantics | None = field(default=None, repr=False, compare=False)
    # Diagnostic-only partition; never consumed by helper execution binding.
    script_diagnostics: ScriptDiagnostics | None = field(default=None, repr=False, compare=False)
    # HAMCP-227: scene, group, template and dashboard diagnostic partition;
    # outside the obligation ledger and the fingerprint like scripts.
    global_sources: GlobalSourceDiagnostics | None = field(default=None, repr=False, compare=False)
    # HAMCP-145: literal input_select state-trigger values for per-option
    # disclosure only.  Never fingerprinted; never dependency authority.
    state_trigger_values: tuple[Any, ...] = field(default=(), repr=False, compare=False)
    # HAMCP-285 R1-H1: the bounded group/zone ``expand`` authority this scan
    # read.  Group-member helpers are held elevated from it; it is never
    # fingerprinted, and absence means membership is unresolved.
    expand_snapshot_evidence: ExpandSnapshotEvidence | None = field(
        default=None, repr=False, compare=False
    )
    # HAMCP-579: service names the configuration calls, for the missing-service
    # check.  Never fingerprinted (see ``ServiceReferences``) and never
    # dependency authority; it is not read by ``entity_dependency_analysis``.
    service_references: ServiceReferences | None = field(
        default=None, repr=False, compare=False
    )
    # HAMCP-619: device, area, floor and label targets and the registry
    # membership they resolve through.  Never fingerprinted (see
    # ``TargetReferences``); it is not read by ``entity_dependency_analysis``.
    target_references: TargetReferences | None = field(
        default=None, repr=False, compare=False
    )
    # HAMCP-191 D4: the identity record of the strings this build bounded;
    # analysis re-scans of the snapshot pass it. Never fingerprinted.
    sanitizer_registry: ReferenceMarkerRegistry | None = field(
        default=None, repr=False, compare=False
    )


def obligation_material(item: DependencyObligation) -> dict[str, Any]:
    """Return bounded deterministic obligation material."""

    return {
        "evidence_id": item.evidence_id,
        "source_type": item.source_type,
        "source_id": item.source_id,
        "source_entity_id": item.source_entity_id,
        "source_name": item.source_name,
        "source_state": item.source_state,
        "config_path": item.config_path,
        "relation": item.relation,
        "outcome": item.outcome,
        "obligation_kind": item.obligation_kind,
        "reason_code": item.reason_code,
        "semantic_category": item.semantic_category,
        "semantic_registry_version": item.semantic_registry_version,
        "semantic_registry_fingerprint": (
            item.semantic_registry_fingerprint
        ),
        "expression_fingerprint": item.expression_fingerprint,
        "configuration_fingerprint": item.configuration_fingerprint,
        "exact_entity_ids": list(item.exact_entity_ids),
        "possible_entity_domains": (
            list(item.possible_entity_domains)
            if item.possible_entity_domains is not None
            else None
        ),
        "literal_selectors": list(item.literal_selectors),
        "external_template_name": item.external_template_name,
        "context_provenance": list(item.context_provenance),
        "limit_exceeded": item.limit_exceeded,
        "lock_projection": item.lock_projection,
        "target_selector_scope": item.target_selector_scope,
        "evidence_bounded": item.evidence_bounded,
    }


def obligation_fingerprint(item: DependencyObligation) -> str:
    encoded = json.dumps(
        obligation_material(item), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def evidence_id(*parts: Any) -> str:
    encoded = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return "ev_" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def dynamic_reference_material(item: DynamicReference) -> dict[str, Any]:
    """Return bounded deterministic identity without exposing raw templates."""

    excerpt_fingerprint = (
        hashlib.sha256(item.excerpt.encode("utf-8")).hexdigest()
        if isinstance(item.excerpt, str)
        else None
    )
    return {
        "evidence_id": item.evidence_id,
        "source_type": item.source_type,
        "source_id": item.source_id,
        "source_entity_id": item.source_entity_id,
        "config_path": item.config_path,
        "warning": item.warning,
        "possible_entity_domains": (
            list(item.possible_entity_domains)
            if isinstance(item.possible_entity_domains, tuple)
            else None
        ),
        "possible_entity_ids": list(item.possible_entity_ids),
        "literal_label_selectors": list(
            item.literal_label_selectors
        ),
        "candidate_resolution_kind": item.candidate_resolution_kind,
        "candidate_resolution_complete": (
            item.candidate_resolution_complete
        ),
        "candidate_resolution_limit_exceeded": (
            item.candidate_resolution_limit_exceeded
        ),
        "excerpt_fingerprint": excerpt_fingerprint,
    }


def dynamic_reference_fingerprint(item: DynamicReference) -> str:
    encoded = json.dumps(
        dynamic_reference_material(item),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def snapshot_fingerprint(
    findings: list[DependencyFinding],
    coverage: list[SourceCoverageItem],
    generation: int,
    automation_action_profiles: list[AutomationActionRiskProfile] | tuple[
        AutomationActionRiskProfile, ...
    ] = (),
    automation_read_failures: list[AutomationReadFailure] | tuple[
        AutomationReadFailure, ...
    ] = (),
    dynamic_references: list[DynamicReference] | tuple[
        DynamicReference, ...
    ] = (),
    dynamic_reference_overflow_count: int = 0,
    dynamic_reference_overflow_fingerprint: str | None = None,
    label_membership_fingerprints: dict[str, str] | None = None,
    label_membership_complete: dict[str, bool] | None = None,
    label_membership_truncated: tuple[str, ...] = (),
    label_registry_complete: bool = False,
    label_selector_authority: dict[
        str, LabelSelectorAuthorityEvidence
    ] | None = None,
    obligations: list[DependencyObligation] | tuple[
        DependencyObligation, ...
    ] = (),
    obligation_overflow_count: int = 0,
    obligation_overflow_fingerprint: str | None = None,
    obligation_ledger_model: str | None = None,
    home_assistant_version: str | None = None,
    home_assistant_version_status: str = "unavailable",
    semantic_evidence: ReviewedCoreSemantics | None = None,
) -> str:
    # HAMCP-579: ``ServiceReferences`` is deliberately not a parameter.  The
    # fingerprint binds stored approvals and cursors; service names are a side
    # field (like ``source_epoch``) so adding the check cannot move it.
    payload = {
        "generation": generation,
        "findings": [
            (item.evidence_id, item.target_entity_id, item.relation, item.config_path)
            for item in findings
        ],
        "coverage": [
            (
                item.source_type,
                item.completeness,
                item.failed_item_count,
                item.obligation_ledger_completeness,
                item.obligation_ledger_failed_item_count,
            )
            for item in coverage
        ],
        "automation_action_profiles": [
            (
                item.source_id,
                item.source_entity_id,
                item.evidence_fingerprint,
                item.complete,
                item.truncated,
            )
            for item in automation_action_profiles
        ],
        "automation_read_failures": [
            (item.source_id, item.source_entity_id, item.reason_code)
            for item in automation_read_failures
        ],
        "dynamic_references": sorted(
            dynamic_reference_fingerprint(item)
            for item in dynamic_references
        ),
        "dynamic_reference_overflow": {
            "count": max(0, int(dynamic_reference_overflow_count)),
            "fingerprint": dynamic_reference_overflow_fingerprint,
        },
        "label_resolution": {
            "complete": bool(label_registry_complete),
            "selector_complete": dict(
                sorted((label_membership_complete or {}).items())
            ),
            "membership_fingerprints": dict(
                sorted((label_membership_fingerprints or {}).items())
            ),
            "truncated": sorted(label_membership_truncated),
            "selector_authority_fingerprints": {
                selector: item.authority_fingerprint
                for selector, item in sorted(
                    (label_selector_authority or {}).items()
                )
            },
        },
        "obligations": sorted(
            obligation_fingerprint(item) for item in obligations
        ),
        "obligation_overflow": {
            "count": max(0, int(obligation_overflow_count)),
            "fingerprint": obligation_overflow_fingerprint,
        },
        "obligation_ledger_model": obligation_ledger_model,
        # The reviewed semantics are version-scoped, so evidence produced
        # against a different running release is different evidence.
        "home_assistant_version": home_assistant_version,
        "home_assistant_version_status": home_assistant_version_status,
    }
    if semantic_evidence is not None:
        payload["reviewed_core_semantics"] = semantic_evidence.material()
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
