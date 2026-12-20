"""Bounded dependency-risk evidence for exact input-boolean actions."""

from __future__ import annotations

import re
from typing import Any

from ..dependency.bounded_sources import bounded_source_entries
from ..dependency.extraction import expand_state_rejections_exclude
from ..errors import client_error_category
from ..untrusted_text import screen_envelope
from ..dependency.index import DependencyIndex
from ..dependency.models import (
    DependencyObligation,
    DependencyIndexSnapshot,
    LABEL_SELECTOR_DIAGNOSTIC_MODEL,
    OBLIGATION_LEDGER_MODEL,
    dynamic_reference_fingerprint,
    obligation_fingerprint,
)
from .models import ChangeRiskAssessment, RiskLevel
from ..dependency.semantic_registry import (
    ReviewedCoreSemantics,
    supported_home_assistant_versions,
)
from .normalize import stable_hash


HELPER_DEPENDENCY_RISK_MODEL = "helper-dependency-risk-v13"
# HAMCP-285: the input_boolean reader wraps the v13 base material (still
# named by ``HELPER_DEPENDENCY_RISK_MODEL``, so the input_select v2 binding
# that wraps the same base is unchanged) in target-scoped relevance.
INPUT_BOOLEAN_DEPENDENCY_MODEL = "helper-dependency-risk-v14"
# Compatibility: persisted bindings from these models stay readable, remain
# projectable for review, and keep readback-first recovery available.  Being
# readable is not authority to execute.
HELPER_DEPENDENCY_RISK_COMPATIBLE_MODELS = frozenset(
    {
        "helper-dependency-risk-v2",
        "helper-dependency-risk-v3",
        "helper-dependency-risk-v4",
        "helper-dependency-risk-v5",
        "helper-dependency-risk-v6",
        "helper-dependency-risk-v7",
        "helper-dependency-risk-v8",
        "helper-dependency-risk-v9",
        "helper-dependency-risk-v10",
        "helper-dependency-risk-v11",
        "helper-dependency-risk-v12",
        HELPER_DEPENDENCY_RISK_MODEL,
        INPUT_BOOLEAN_DEPENDENCY_MODEL,
    }
)
# Execution authority: only current-model evidence may authorize approval,
# lock projection, or dispatch.  An older compatible model describes a
# superseded dependency question and requires an explicit replan; it must
# never be presented as directly executable.
HELPER_DEPENDENCY_RISK_EXECUTION_MODELS = frozenset(
    {INPUT_BOOLEAN_DEPENDENCY_MODEL}
)
MAX_RELEVANT_AUTOMATIONS = 50
MAX_RELEVANT_OBLIGATIONS = 256
MAX_RELEVANT_DYNAMIC_REFERENCES = 32
MAX_DYNAMIC_REFERENCES_EVALUATED = 64
MAX_RESOLVED_CANDIDATES_PER_EXPRESSION = 128
MAX_TOTAL_RESOLVED_CANDIDATES = 512
MAX_UNREADABLE_AUTOMATIONS = 50
MAX_SELECTOR_AUTHORITY_DIAGNOSTICS = 256
MAX_SELECTOR_AUTHORITY_REASON_CODES = 16
_AUTOMATION_RESOURCE_ID = re.compile(
    r"^[a-z0-9][a-z0-9_.-]{0,255}$"
)
_CONSEQUENCE_RANK = {
    "none": 0,
    "unknown": 1,
    "direct": 2,
    "safety_critical": 3,
}
_NON_CAUSAL_RELATIONS = frozenset(
    {"action_data", "action_target", "service_target"}
)
_CONSERVATIVE_ALL_AUTOMATION_LOCK_REASONS = frozenset(
    {
        "automation_configuration_read_failure",
        "automation_inventory_incomplete",
        "blueprint_inventory_incomplete",
        "home_assistant_version_unavailable",
        "home_assistant_version_unreadable",
        "home_assistant_version_unsupported",
        "obligation_coverage_failure",
        "obligation_ledger_model_unsupported",
        "obligation_ledger_truncated",
        "obligation_projection_limit_exceeded",
    }
)
_EXECUTION_BLOCKING_COVERAGE_REASONS = frozenset(
    {
        "dependency_index_not_fresh",
        "dependency_index_payload_truncated",
        "home_assistant_version_unavailable",
        "home_assistant_version_unreadable",
        "home_assistant_version_unsupported",
    }
)
# HAMCP-274 target-scoped relevance (input_select v2 and, since HAMCP-285,
# the input_boolean v14 reader).  These
# coverage reasons name the exact automations they concern, so when every
# counted failure is attributable to a named source only that source becomes
# relevant (opaque) instead of every automation in the installation.
_TARGET_ATTRIBUTABLE_COVERAGE_REASONS = frozenset(
    {
        "automation_configuration_read_failure",
        "automation_inventory_incomplete",
        "blueprint_inventory_incomplete",
        "obligation_coverage_failure",
        # Every relevant obligation is still counted and attributed; only the
        # retained evidence list is bounded.
        "obligation_projection_limit_exceeded",
    }
)
# Provider-level synthetic sources stand for automations the scan could not
# enumerate.  They can never be attributed to a named automation.
_UNATTRIBUTABLE_COVERAGE_SOURCES = frozenset(
    {"dependency_provider", "dependency_provider_pending_writes"}
)
# Relationships that say a consumer is in scope only because evidence about
# it is missing.  They are not a reference to the helper, so they can never
# carry a positive physical-consequence label (OD-4, HAMCP-274 C).
_OPAQUE_CONSUMER_RELATIONSHIPS = frozenset(
    {
        "bounded_semantic_opaque",
        "coverage_failure_consequence_scope",
        "unreadable_consequence_scope",
    }
)
_CONSERVATIVE_SCOPE_RELATIONSHIPS = frozenset(
    {"conservative_consequence_scope"}
)
_CONSUMER_CLASS_RANK = {"referenced": 0, "opaque": 1, "conservative_scope": 2}
# Only a malformed record can be attributed per entity; every other selector
# failure leaves the selector unresolved for every target.
_TARGET_ATTRIBUTABLE_SELECTOR_FAILURES = frozenset(
    {"entity_registry_malformed_relevant_record"}
)


def _bounded_reason_codes(*values: Any) -> list[str]:
    """Return canonical bounded reason codes for persisted authority fields."""

    result = {
        item
        for value in values
        for item in (value if isinstance(value, (list, set, tuple)) else ())
        if isinstance(item, str)
        and 1 <= len(item) <= 96
        and item[0].isalpha()
        and item == item.lower()
        and item.replace("_", "a").isalnum()
    }
    return sorted(result, key=lambda item: item.encode("utf-8"))[:32]


def _safe_automation_identity(
    source_id: str, source_entity_id: str | None
) -> str:
    if (
        isinstance(source_entity_id, str)
        and source_entity_id.startswith("automation.")
        and len(source_entity_id) <= 255
        and source_entity_id == source_entity_id.strip().lower()
    ):
        return source_entity_id
    return "automation_source_" + stable_hash(str(source_id))[:16]


def _safe_automation_resource_identity(
    source_id: str, source_entity_id: str | None
) -> str | None:
    candidate = source_id
    if source_id == source_entity_id and source_id.startswith("automation."):
        candidate = source_id.removeprefix("automation.")
    if (
        isinstance(candidate, str)
        and candidate == candidate.strip().lower()
        and _AUTOMATION_RESOURCE_ID.fullmatch(candidate)
    ):
        return candidate
    return None


def _resolved_dynamic_reference_evidence(
    item: Any,
    *,
    snapshot: DependencyIndexSnapshot,
    entity_id: str,
) -> dict[str, Any]:
    direct_candidates = sorted(
        {
            value
            for value in getattr(item, "possible_entity_ids", ())
            if isinstance(value, str)
        },
        key=lambda value: value.encode("utf-8"),
    )
    labels = sorted(
        {
            value
            for value in getattr(
                item, "literal_label_selectors", ()
            )
            if isinstance(value, str)
        },
        key=lambda value: value.encode("utf-8"),
    )
    possible_domains = getattr(item, "possible_entity_domains", None)
    exact_domains = (
        sorted(set(possible_domains))
        if isinstance(possible_domains, tuple)
        else []
    )
    complete = bool(
        getattr(item, "candidate_resolution_complete", False)
    )
    limit_exceeded = bool(
        getattr(
            item, "candidate_resolution_limit_exceeded", False
        )
    )
    reason_codes: list[str] = []
    label_fingerprints: dict[str, str] = {}
    label_candidates: set[str] = set()
    truncated_labels = set(snapshot.label_membership_truncated)
    if labels:
        for selector in labels:
            membership = snapshot.label_memberships.get(selector)
            fingerprint = snapshot.label_membership_fingerprints.get(
                selector
            )
            selector_complete = snapshot.label_membership_complete.get(
                selector,
                snapshot.label_registry_complete,
            )
            if (
                membership is None
                or not isinstance(fingerprint, str)
                or selector in truncated_labels
                or selector_complete is not True
            ):
                complete = False
                if not snapshot.label_registry_complete:
                    reason_codes.append(
                        "label_registry_evidence_incomplete"
                    )
                reason_codes.append(
                    "label_membership_evidence_incomplete"
                )
                continue
            label_candidates.update(membership)
            label_fingerprints[selector] = fingerprint

    candidates = sorted(
        set(direct_candidates).union(label_candidates),
        key=lambda value: value.encode("utf-8"),
    )
    if len(candidates) > MAX_RESOLVED_CANDIDATES_PER_EXPRESSION:
        candidates = candidates[
            :MAX_RESOLVED_CANDIDATES_PER_EXPRESSION
        ]
        complete = False
        limit_exceeded = True
        reason_codes.append("dynamic_reference_resolution_limit_exceeded")
    if limit_exceeded:
        complete = False
        reason_codes.append("dynamic_reference_resolution_limit_exceeded")

    # Preserve the Beta 37 exact-domain proof for its narrowly reviewed shape,
    # including historical in-memory test fixtures that predate the additive
    # candidate fields.
    proven_other_domain = bool(
        not limit_exceeded
        and exact_domains
        # HAMCP-145: the target's own domain; identical for input_boolean.
        and entity_id.split(".", 1)[0] not in exact_domains
    )
    if proven_other_domain and not labels:
        complete = True
    if complete and candidates:
        target_membership = (
            "included" if entity_id in candidates else "excluded"
        )
    elif complete and proven_other_domain:
        target_membership = "excluded"
    else:
        target_membership = "unresolved"
        reason_codes.append("dynamic_reference_target_unresolved")

    expression_fingerprint = dynamic_reference_fingerprint(item)
    configuration_path = str(item.config_path)
    if len(configuration_path.encode("utf-8")) > 256:
        configuration_path = (
            "oversized_sha256:" + stable_hash(configuration_path)
        )
    evidence = {
        "source_object_id": _safe_automation_identity(
            item.source_id, item.source_entity_id
        ),
        "configuration_path": configuration_path,
        "expression_fingerprint": expression_fingerprint,
        "resolution_kind": str(
            getattr(item, "candidate_resolution_kind", "unresolved")
        ),
        "candidate_entity_ids": candidates,
        "candidate_set_fingerprint": stable_hash(candidates),
        "explicit_candidate_fingerprint": stable_hash(
            direct_candidates
        ),
        "literal_label_selectors": labels,
        "label_membership_fingerprints": dict(
            sorted(label_fingerprints.items())
        ),
        "possible_entity_domains": exact_domains,
        "target_membership": target_membership,
        "complete": complete,
        "truncated": limit_exceeded,
        "reason_codes": sorted(set(reason_codes)),
    }
    return {
        **evidence,
        "evidence_fingerprint": stable_hash(evidence),
        "source_id": item.source_id,
    }


def _bounded_dynamic_fingerprints(
    items: list[dict[str, Any]],
) -> tuple[list[str], bool]:
    values = sorted(
        {
            str(item["evidence_fingerprint"])
            for item in items
        }
    )
    if len(values) <= MAX_RELEVANT_DYNAMIC_REFERENCES:
        return values, False
    retained = values[: MAX_RELEVANT_DYNAMIC_REFERENCES - 1]
    retained.append("overflow_sha256:" + stable_hash(values))
    return retained, True


def _bounded_unreadable_automation_evidence(
    snapshot: DependencyIndexSnapshot,
    coverage_failed_count: int,
) -> tuple[list[str], int, str, bool]:
    projected = sorted(
        {
            _safe_automation_identity(
                item.source_id, item.source_entity_id
            )
            for item in snapshot.automation_read_failures
        },
        key=lambda item: item.encode("utf-8"),
    )
    count = max(coverage_failed_count, len(projected))
    fingerprint = stable_hash(
        {
            "count": count,
            "failures": [
                {
                    "automation_id": _safe_automation_identity(
                        item.source_id, item.source_entity_id
                    ),
                    "reason_code": item.reason_code,
                }
                for item in sorted(
                    snapshot.automation_read_failures,
                    key=lambda candidate: (
                        candidate.source_entity_id or "",
                        candidate.source_id,
                        candidate.reason_code,
                    ),
                )
            ],
        }
    )
    clipped = len(projected) > MAX_UNREADABLE_AUTOMATIONS
    if clipped:
        projected = [
            *projected[: MAX_UNREADABLE_AUTOMATIONS - 1],
            "overflow_sha256:" + fingerprint,
        ]
    elif count and not projected:
        projected = ["unidentified_sha256:" + fingerprint]
    return projected, count, fingerprint, clipped


def _causal_automation_sources(
    snapshot: DependencyIndexSnapshot, entity_id: str
) -> dict[str, set[str]]:
    findings = [
        item
        for item in snapshot.findings
        if item.target_entity_id == entity_id
        and item.source_type == "automation"
    ]
    resolved_blueprints = {
        item.source_id
        for item in findings
        if item.relation == "blueprint_resolved_role"
    }
    sources: dict[str, set[str]] = {}
    for item in findings:
        if item.relation in _NON_CAUSAL_RELATIONS:
            continue
        if (
            item.relation == "blueprint_input"
            and item.source_id in resolved_blueprints
        ):
            continue
        if item.relation == "blueprint_resolved_role" and not any(
            marker in item.config_path
            for marker in (
                "condition",
                "trigger",
                "wait_for_trigger",
            )
        ):
            continue
        sources.setdefault(item.source_id, set()).add(item.relation)
    return sources


def target_scoped_label_disposition(
    snapshot: DependencyIndexSnapshot,
    selector: str,
    evidence: Any,
    *,
    entity_id: str,
) -> str:
    """Return whether one label selector includes one exact target.

    A complete selector is decided by its membership.  An incomplete selector
    is decided for this target only when its sole failure is malformed
    registry records that each name another valid entity: the target's own
    well-formed record (or its absence) then fixes its label membership.  A
    malformed record naming the target, an unattributable record, or any other
    failure leaves the selector unresolved for this target.
    """

    candidates = snapshot.label_memberships.get(selector)
    if evidence.complete:
        return (
            "included"
            if candidates is not None and entity_id in candidates
            else "excluded"
        )
    if (
        candidates is None
        or selector in set(snapshot.label_membership_truncated)
        or not evidence.failure_reason_codes
        or not set(evidence.failure_reason_codes).issubset(
            _TARGET_ATTRIBUTABLE_SELECTOR_FAILURES
        )
        or getattr(evidence, "malformed_unattributable_record_count", 1) != 0
        or entity_id in getattr(evidence, "malformed_record_entity_ids", ())
        or evidence.entity_inventory_available is not True
        or evidence.label_inventory_available is not True
        or evidence.label_inventory_complete is not True
        or evidence.raw_bound_exceeded
    ):
        return "unresolved"
    return "included" if entity_id in candidates else "excluded"


def _selector_authority_diagnostics(
    snapshot: DependencyIndexSnapshot,
    *,
    entity_id: str,
    target_scoped: bool = False,
) -> list[dict[str, Any]]:
    """Project bounded, hash-safe selector diagnostics for persistence.

    Target-scoped projection (HAMCP-274) retains only selectors that include
    the target or remain unresolved for it; a selector proven not to contain
    the target is unrelated evidence and is counted by the caller instead.
    """

    projected: list[dict[str, Any]] = []
    ordered = sorted(
        getattr(snapshot, "label_selector_authority", {}).items(),
        key=lambda item: item[1].selector_fingerprint,
    )
    if target_scoped:
        ordered = [
            (selector, evidence)
            for selector, evidence in ordered
            if target_scoped_label_disposition(
                snapshot, selector, evidence, entity_id=entity_id
            )
            != "excluded"
        ]
    ordered = ordered[:MAX_SELECTOR_AUTHORITY_DIAGNOSTICS]
    for selector, evidence in ordered:
        reason_codes = sorted(
            {
                str(reason)[:96]
                for reason in evidence.failure_reason_codes
                if isinstance(reason, str) and reason
            }
        )[:MAX_SELECTOR_AUTHORITY_REASON_CODES]
        candidates = snapshot.label_memberships.get(selector, ())
        target_disposition = (
            target_scoped_label_disposition(
                snapshot, selector, evidence, entity_id=entity_id
            )
            if target_scoped
            else "included"
            if evidence.complete and entity_id in candidates
            else "excluded"
            if evidence.complete
            else "unresolved"
        )
        record = {
            "model": LABEL_SELECTOR_DIAGNOSTIC_MODEL,
            "selector_fingerprint": evidence.selector_fingerprint,
            "lookup_mode": str(evidence.lookup_mode)[:64],
            "resolved_label_fingerprint": (
                evidence.resolved_label_fingerprint
            ),
            "complete": bool(evidence.complete),
            "complete_disposition": (
                "complete" if evidence.complete else "incomplete"
            ),
            "failure_reason_codes": reason_codes,
            "membership_count": max(0, int(evidence.membership_count)),
            "membership_fingerprint": evidence.membership_fingerprint,
            "candidate_count": max(0, int(evidence.candidate_count)),
            "candidate_complete": bool(evidence.candidate_complete),
            "target_disposition": target_disposition,
            "entity_inventory_available": bool(
                evidence.entity_inventory_available
            ),
            "entity_inventory_complete": bool(
                evidence.entity_inventory_complete
            ),
            "label_inventory_available": bool(
                evidence.label_inventory_available
            ),
            "label_inventory_complete": bool(
                evidence.label_inventory_complete
            ),
            "raw_entity_record_count": max(
                0, int(evidence.raw_entity_record_count)
            ),
            "canonical_unique_record_count": max(
                0, int(evidence.canonical_unique_record_count)
            ),
            "identical_duplicates_collapsed": max(
                0, int(evidence.identical_duplicates_collapsed)
            ),
            "conflicting_duplicate_count": max(
                0, int(evidence.conflicting_duplicate_count)
            ),
            "malformed_relevant_record_count": max(
                0, int(evidence.malformed_relevant_record_count)
            ),
            "raw_bound_exceeded": bool(evidence.raw_bound_exceeded),
            "authority_fingerprint": evidence.authority_fingerprint,
            "anomaly_fingerprint": evidence.anomaly_fingerprint,
            "snapshot_generation": snapshot.generation,
            "snapshot_fingerprint": snapshot.fingerprint,
            "snapshot_source_epoch": snapshot.source_epoch,
        }
        if target_scoped:
            # Only a malformed record naming the target is reported by
            # entity_id; records naming other entities have no effect here.
            record["malformed_target_record"] = entity_id in getattr(
                evidence, "malformed_record_entity_ids", ()
            )
            record["malformed_record_entity_ids"] = (
                [entity_id] if record["malformed_target_record"] else []
            )
            record["malformed_unattributable_record_count"] = max(
                0,
                int(
                    getattr(
                        evidence, "malformed_unattributable_record_count", 0
                    )
                ),
            )
        record["diagnostic_fingerprint"] = stable_hash(record)
        projected.append(record)
    return projected


def _failed_binding(entity_id: str, completeness: str) -> dict[str, Any]:
    material = {
        "model": HELPER_DEPENDENCY_RISK_MODEL,
        "entity_id": entity_id,
        "completeness": completeness,
        "evidence_complete": False,
        "consequence_evidence_complete": False,
        "coverage_complete": False,
        "semantic_precision": "coverage_failure",
        "execution_contract_complete": False,
        "execution_block_reason_codes": [
            "dependency_evidence_unavailable"
        ],
        "consequence_uncertainty_reason_codes": [
            "dependency_evidence_unavailable"
        ],
        "owner_decision_required": True,
        "execution_eligible": False,
        "physical_consequence": "unknown",
        "relevant_downstream_object_ids": [],
        "downstream_automation_resource_ids": [],
        "consequential_downstream_object_ids": [],
        "downstream_profiles": [],
        "target_relevant_dynamic_reference_count": 0,
        "target_relevant_dynamic_reference_fingerprints": [],
        "resolved_dynamic_reference_evidence": [],
        "resolved_target_dynamic_reference_count": 0,
        "unresolved_dynamic_reference_count": 0,
        "unreadable_automation_count": 0,
        "unreadable_automation_ids": [],
        "unreadable_automation_fingerprint": stable_hash([]),
        "dynamic_reference_overflow_count": 0,
        "dynamic_reference_overflow_fingerprint": None,
        "dynamic_evaluation_overflow_count": 0,
        "dynamic_evaluation_overflow_fingerprint": None,
        "dynamic_resolution_reason_codes": [],
        "opaque_obligation_count": 0,
        "coverage_failure_count": 1,
        "obligation_evidence": [],
        "selector_authority_diagnostics": [],
        "selector_authority_diagnostic_count": 0,
        "selector_authority_diagnostic_fingerprint": stable_hash([]),
        "obligation_overflow_count": 0,
        "obligation_overflow_fingerprint": None,
        "dependency_lock_projection": {
            "exact_helper_dependency": True,
            "conservative_helper_dependency": True,
            "automation_resource_ids": [],
            "custom_template_reload": False,
        },
        "truncated": completeness == "truncated",
    }
    return {
        **material,
        "unrelated_dynamic_reference_count": 0,
        "evidence_fingerprint": stable_hash(material),
    }


def _obligation_targets_helper(
    item: DependencyObligation, entity_id: str
) -> str:
    """Project one target-independent terminal to one exact helper.

    The obligation ledger is authoritative for semantic coverage.  A finite
    exact-dependency candidate set and a non-``None`` domain set are complete
    target-selection evidence by that contract.  Missing candidate/domain
    proof remains opaque; it is never treated as an exclusion merely because
    the target was not observed.
    """

    # Retained candidate material can accompany a failed or clipped analysis.
    # Such material is diagnostic only and can never restore target authority.
    if item.coverage_failure_authority:
        return "coverage_failure"
    if (
        item.obligation_kind == "structured_entity_reference"
        and item.relation in _NON_CAUSAL_RELATIONS
    ):
        # A literal action target/data value describes the downstream effect;
        # it is not evidence that changing the helper can reach the action.
        # Template reads in those same configuration paths remain causal and
        # must continue through the ledger below.
        return "proven_dependency_neutral"
    if (
        item.outcome == "exact_dependency"
        and entity_id in item.exact_entity_ids
    ):
        # Exact inclusion is monotonic safety evidence.  A contradictory
        # target-scope annotation must never erase it or diverge from F3,
        # which independently retains exact helper locks from the same item.
        return "exact_dependency"
    scope = item.target_selector_scope or "target_capable"
    if scope == "dependency_neutral":
        return "proven_dependency_neutral"
    if scope == "closed_finite_candidates":
        return (
            "exact_dependency"
            if entity_id in item.exact_entity_ids
            else "proven_target_exclusion"
        )
    if scope == "closed_entity_domains":
        if entity_id in item.exact_entity_ids:
            return "exact_dependency"
        domains = item.possible_entity_domains
        target_domain = entity_id.split(".", 1)[0]
        if domains is not None and target_domain not in domains:
            return "proven_target_exclusion"
        return "bounded_semantic_opaque"
    # A target-capable scope remains opaque even when it retains finite hints.
    # This is what keeps a known inclusion plus unresolved provenance, unknown
    # extension, or incomplete registry evidence conservative.  The risk
    # layer consumes the analyzer's scope; it never promotes hints into proof.
    return "bounded_semantic_opaque"


def _project_obligation(
    item: DependencyObligation, *, target_outcome: str
) -> dict[str, Any]:
    projected = {
        "evidence_id": item.evidence_id,
        "source_object_id": _safe_automation_identity(
            item.source_id, item.source_entity_id
        ),
        "configuration_path": str(item.config_path)[:256],
        "relation": item.relation,
        "ledger_outcome": item.outcome,
        "target_outcome": target_outcome,
        "obligation_kind": item.obligation_kind,
        "reason_code": item.reason_code,
        "semantic_category": item.semantic_category,
        "semantic_registry_version": item.semantic_registry_version,
        "semantic_registry_fingerprint": (
            item.semantic_registry_fingerprint
        ),
        "expression_fingerprint": item.expression_fingerprint,
        "configuration_fingerprint": item.configuration_fingerprint,
        "candidate_entity_ids": list(item.exact_entity_ids),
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
    }
    # Helper approvals bind semantic/configuration identity, not display labels
    # or the automation's enabled state.  The index-level ledger fingerprint
    # may include that diagnostic metadata, but irrelevant presentation changes
    # must not invalidate an otherwise identical helper approval.
    projected["obligation_fingerprint"] = stable_hash(projected)
    projected["target_projection_fingerprint"] = stable_hash(
        projected
    )
    return projected


def _non_relevant_obligation_material(
    projected: dict[str, Any],
) -> dict[str, Any]:
    """Return target-exclusion semantics without unrelated config bytes.

    A complete automation configuration fingerprint is material for an exact
    or opaque dependency because its downstream effect is approval-bound.  It
    is deliberately not material for an obligation already proven irrelevant
    to the exact helper: changing an unrelated notification message must not
    stale that helper approval.  If the edit introduces the helper, the new
    target outcome moves into the relevant projection and changes the binding.
    """

    return {
        key: value
        for key, value in projected.items()
        if key
        not in {
            "configuration_fingerprint",
            "evidence_id",
            "obligation_fingerprint",
            "target_projection_fingerprint",
        }
    }


def _project_downstream_profile(
    *,
    source_id: str,
    relationships: set[str],
    profile: Any,
) -> tuple[dict[str, Any], str | None]:
    resource_id = _safe_automation_resource_identity(
        source_id,
        profile.source_entity_id if profile is not None else None,
    )
    identity = _safe_automation_identity(
        source_id,
        profile.source_entity_id if profile is not None else None,
    )
    if profile is None:
        return (
            {
                "automation_id": identity,
                "automation_resource_id": resource_id,
                "relationships": sorted(relationships),
                "physical_consequence": "unknown",
                "complete": False,
                "analysis_complete": False,
                "semantic_complete": False,
                "presentation_truncated": False,
                "processing_limit_exceeded": False,
                "processing_limit_reason": "action_profile_unavailable",
                "processing_observed_action_step_count": 0,
                "processing_action_step_limit": 0,
                "processing_action_depth_limit": 0,
                "processing_observed_effect_node_count": 0,
                "processing_effect_node_limit": 0,
                "processing_effect_depth_limit": 0,
                "processing_overflow_fingerprint": None,
                "truncated": False,
                "action_domains": [],
                "action_domain_count": 0,
                "action_domains_fingerprint": stable_hash([]),
                "services": [],
                "service_count": 0,
                "services_fingerprint": stable_hash([]),
                "reason_codes": ["action_profile_unavailable"],
                "reason_code_count": 1,
                "reason_codes_fingerprint": stable_hash(
                    ["action_profile_unavailable"]
                ),
                "effect_projection_model": "unavailable",
                "effect_targets": [],
                "effect_target_count": 0,
                "effect_targets_fingerprint": stable_hash([]),
                "effect_data": [],
                "effect_data_count": 0,
                "effect_data_fingerprint": stable_hash([]),
                "effect_structure_fingerprint": stable_hash(
                    {"source_id": source_id, "structure": "unavailable"}
                ),
                "effect_projection_fingerprint": stable_hash(
                    {"source_id": source_id, "effect": "unavailable"}
                ),
                "effect_projection_clipped": False,
                "profile_fingerprint": stable_hash(
                    {"source_id": source_id, "missing": True}
                ),
            },
            "action_profile_unavailable",
        )
    projected = {
        "automation_id": identity,
        "automation_resource_id": resource_id,
        "relationships": sorted(relationships),
        "physical_consequence": profile.physical_consequence,
        "complete": profile.complete,
        "analysis_complete": profile.analysis_complete,
        "semantic_complete": profile.semantic_complete,
        "presentation_truncated": profile.presentation_truncated,
        "processing_limit_exceeded": profile.processing_limit_exceeded,
        "processing_limit_reason": profile.processing_limit_reason,
        "processing_observed_action_step_count": (
            profile.processing_observed_action_step_count
        ),
        "processing_action_step_limit": profile.processing_action_step_limit,
        "processing_action_depth_limit": profile.processing_action_depth_limit,
        "processing_observed_effect_node_count": (
            profile.processing_observed_effect_node_count
        ),
        "processing_effect_node_limit": profile.processing_effect_node_limit,
        "processing_effect_depth_limit": profile.processing_effect_depth_limit,
        "processing_overflow_fingerprint": (
            profile.processing_overflow_fingerprint
        ),
        "truncated": profile.truncated,
        "action_domains": list(profile.action_domains),
        "action_domain_count": profile.action_domain_count,
        "action_domains_fingerprint": profile.action_domains_fingerprint,
        "services": list(profile.services),
        "service_count": profile.service_count,
        "services_fingerprint": profile.services_fingerprint,
        "reason_codes": list(profile.reason_codes),
        "reason_code_count": profile.reason_code_count,
        "reason_codes_fingerprint": profile.reason_codes_fingerprint,
        "effect_projection_model": profile.effect_projection_model,
        "effect_targets": list(profile.effect_targets),
        "effect_target_count": profile.effect_target_count,
        "effect_targets_fingerprint": profile.effect_targets_fingerprint,
        "effect_data": list(profile.effect_data),
        "effect_data_count": profile.effect_data_count,
        "effect_data_fingerprint": profile.effect_data_fingerprint,
        "effect_structure_fingerprint": (
            profile.effect_structure_fingerprint
        ),
        "effect_projection_fingerprint": (
            profile.effect_projection_fingerprint
        ),
        "effect_projection_clipped": profile.effect_projection_clipped,
        "profile_fingerprint": profile.evidence_fingerprint,
    }
    if resource_id is None:
        return projected, "automation_lock_identity_unavailable"
    if profile.processing_limit_exceeded or not profile.analysis_complete:
        return projected, "action_profile_processing_limit_exceeded"
    if not profile.semantic_complete:
        return projected, "action_profile_semantic_incomplete"
    if not profile.complete:
        return projected, (
            "action_profile_truncated"
            if profile.truncated
            else "action_profile_incomplete"
        )
    return projected, None


def _attributable_coverage_sources(
    snapshot: DependencyIndexSnapshot,
    *,
    projected_pairs: list[tuple[dict[str, Any], DependencyObligation]],
    automation_coverage: Any,
    automation_completeness: Any,
    automation_failures: Any,
    blueprint_coverage: Any,
    blueprint_completeness: Any,
    blueprint_failures: Any,
) -> set[str] | None:
    """Return the named sources behind every counted gap, or ``None``.

    ``None`` means at least one counted failure cannot be tied to a named
    automation (inventory overflow, an unreconciled write journal, missing or
    unavailable coverage, or a count the named sources do not explain).
    """

    failed_by_type: dict[str, set[str]] = {"automation": set(), "blueprint": set()}
    for source_item, obligation in projected_pairs:
        if source_item["target_outcome"] == "coverage_failure":
            failed_by_type.setdefault(obligation.source_type, set()).add(
                obligation.source_id
            )
    read_failures = {item.source_id for item in snapshot.automation_read_failures}
    failed_by_type["automation"].update(read_failures)
    named = set().union(*failed_by_type.values())
    if named & _UNATTRIBUTABLE_COVERAGE_SOURCES:
        return None
    for coverage, completeness, failures, source_type in (
        (automation_coverage, automation_completeness, automation_failures, "automation"),
        (blueprint_coverage, blueprint_completeness, blueprint_failures, "blueprint"),
    ):
        if coverage is None or completeness not in {"complete", "partial"}:
            return None
        if type(failures) is not int or failures < 0:
            return None
        if failures > len(failed_by_type[source_type]):
            return None
        if completeness == "partial" and not failures:
            return None
    return named


def _consumer_class(relationships: set[str]) -> str:
    if relationships - _OPAQUE_CONSUMER_RELATIONSHIPS - _CONSERVATIVE_SCOPE_RELATIONSHIPS:
        return "referenced"
    if relationships & _OPAQUE_CONSUMER_RELATIONSHIPS:
        return "opaque"
    return "conservative_scope"


def _target_scoped_consumers(
    relevant: dict[str, set[str]],
    profiles_by_source: dict[str, Any],
) -> tuple[list[dict[str, Any]], str, set[str], dict[str, Any]]:
    """Project every relevant consumer; disclose a bounded, ranked prefix.

    The physical-consequence label is positive evidence only: a consumer that
    references the helper contributes its profile's consequence, while a
    consumer in scope only because evidence is missing contributes at most
    ``unknown``.  The highest consequence among those is disclosed separately
    as ``potential_physical_consequence`` so it is never hidden.
    """

    rows = []
    failures: set[str] = set()
    observed = "none"
    potential = "none"
    lock_identity_unavailable = False
    for source_id in sorted(relevant):
        relationships = relevant[source_id]
        profile, failure = _project_downstream_profile(
            source_id=source_id,
            relationships=relationships,
            profile=profiles_by_source.get(source_id),
        )
        if failure:
            failures.add(failure)
        if not isinstance(profile.get("automation_resource_id"), str):
            lock_identity_unavailable = True
        consumer_class = _consumer_class(relationships)
        profile["evidence_class"] = consumer_class
        raw = str(profile["physical_consequence"])
        contribution = (
            raw
            if consumer_class == "referenced"
            else "none"
            if raw == "none"
            else "unknown"
        )
        if _CONSEQUENCE_RANK.get(contribution, 1) > _CONSEQUENCE_RANK.get(observed, 0):
            observed = contribution
        if _CONSEQUENCE_RANK.get(raw, 1) > _CONSEQUENCE_RANK.get(potential, 0):
            potential = raw
        rows.append(profile)
    # Referenced consumers first, then the strongest consequence, then id.
    ranked = sorted(
        rows,
        key=lambda item: (
            _CONSUMER_CLASS_RANK[item["evidence_class"]],
            -_CONSEQUENCE_RANK.get(str(item["physical_consequence"]), 1),
            str(item["automation_id"]),
        ),
    )
    counts = {key: 0 for key in _CONSUMER_CLASS_RANK}
    consequence_counts = {key: 0 for key in _CONSEQUENCE_RANK}
    for item in rows:
        counts[item["evidence_class"]] += 1
        consequence_counts[
            str(item["physical_consequence"])
            if str(item["physical_consequence"]) in consequence_counts
            else "unknown"
        ] += 1
    retained = ranked[:MAX_RELEVANT_AUTOMATIONS]
    disclosure = {
        "relevant_consumer_count": len(rows),
        "relevant_consumer_counts_by_class": counts,
        "relevant_consumer_counts_by_consequence": consequence_counts,
        "relevant_consumers_disclosed": len(retained),
        "relevant_consumers_truncated": len(rows) > len(retained),
        # Binds every consumer, including the ones beyond the disclosure
        # bound, so the approval hash covers the full relevant set.
        "relevant_consumer_fingerprint": stable_hash(
            [
                [
                    item["automation_id"],
                    item["evidence_class"],
                    item["relationships"],
                    item["profile_fingerprint"],
                ]
                for item in rows
            ]
        ),
        "potential_physical_consequence": potential,
        "lock_identity_unavailable": lock_identity_unavailable,
    }
    return retained, observed, failures, disclosure


# HAMCP-285 R1-H1: a consumer that references a group containing the helper
# (state trigger, state condition, ``is_state``) is not attributed to the
# helper until HAMCP-287.  Until then group membership withholds the
# unreferenced/excluded result instead of claiming the helper is unconsumed.
GROUP_MEMBERSHIP_UNATTRIBUTED_REASON = "group_membership_consumers_unattributed"
GROUP_MEMBERSHIP_UNRESOLVED_REASON = "group_membership_unresolved"
MAX_GROUP_MEMBERSHIP_DEPTH = 8
MAX_GROUP_MEMBERSHIP_DISCLOSURE = 16


def _group_membership_hold(
    snapshot: Any, entity_id: str
) -> dict[str, Any] | None:
    """Groups that contain ``entity_id``, or why that cannot be decided.

    Membership is read from the same bounded ``expand`` authority the index
    uses for ``expand('group.x')``.  For the two supported helper domains
    (input_boolean, input_select) only a ``group.*`` entity, or a
    group-sourced entity of the target's own domain, can contain the target.
    Pinned Core 2026.10.3 has no group platform for either domain; its
    sensor group accepts sensor, number and input_number members, but no
    platform group accepts input_boolean or input_select.  Returns ``None``
    only when the evidence proves the target is in no group; a non-member's
    binding is then unchanged.
    """

    evidence = getattr(snapshot, "expand_snapshot_evidence", None)
    target_domain = entity_id.split(".", 1)[0]
    unresolved: set[str] = set()
    possible: set[str] = set()
    parents: dict[str, set[str]] = {}
    if evidence is None:
        unresolved.add("group_membership_evidence_unavailable")
    else:
        # HAMCP-301: a rejected state record attributed outside ``group``,
        # ``zone`` and the target's domain cannot contain the target.
        if not evidence.state_inventory_complete and not (
            expand_state_rejections_exclude(evidence, domain=target_domain)
        ):
            unresolved.add("group_membership_state_inventory_incomplete")
        for group_id, item in sorted(evidence.entities.items()):
            group_domain = group_id.split(".", 1)[0]
            if item.expandable_kind == "group" and group_domain in {
                "group",
                target_domain,
            }:
                if not item.membership_complete:
                    unresolved.add("group_membership_incomplete")
                    possible.add(group_id)
                for member in item.member_entity_ids:
                    parents.setdefault(member, set()).add(group_id)
            elif item.expandable_kind == "unknown" and group_domain == "group":
                unresolved.add("group_membership_source_unknown")
                possible.add(group_id)
    depths: dict[str, int] = {}
    frontier = {entity_id}
    for depth in range(1, MAX_GROUP_MEMBERSHIP_DEPTH + 1):
        frontier = {
            group_id
            for member in frontier
            for group_id in parents.get(member, ())
            if group_id not in depths and group_id != entity_id
        }
        for group_id in frontier:
            depths[group_id] = depth
        if not frontier:
            break
    else:
        if any(
            group_id not in depths and group_id != entity_id
            for member in frontier
            for group_id in parents.get(member, ())
        ):
            unresolved.add("group_membership_depth_exceeded")
    if not depths and not unresolved:
        return None
    records = sorted(
        [
            {
                "group_entity_id": group_id,
                "membership": "direct" if depth == 1 else "nested",
                "depth": depth,
            }
            for group_id, depth in depths.items()
        ]
        + [
            {
                "group_entity_id": group_id,
                "membership": "possible",
                "depth": None,
            }
            for group_id in possible - set(depths)
        ],
        key=lambda item: (
            {"direct": 0, "nested": 1, "possible": 2}[item["membership"]],
            item["group_entity_id"],
        ),
    )
    return {
        "reason_code": (
            GROUP_MEMBERSHIP_UNRESOLVED_REASON
            if unresolved and not depths
            else GROUP_MEMBERSHIP_UNATTRIBUTED_REASON
        ),
        "membership_resolved": not unresolved,
        "unresolved_reason_codes": sorted(unresolved),
        "groups": records[:MAX_GROUP_MEMBERSHIP_DISCLOSURE],
        "group_count": len(records),
        "groups_truncated": len(records) > MAX_GROUP_MEMBERSHIP_DISCLOSURE,
        "groups_fingerprint": stable_hash(records),
        "maximum_depth": MAX_GROUP_MEMBERSHIP_DEPTH,
    }


def _build_obligation_binding(
    snapshot: DependencyIndexSnapshot,
    *,
    entity_id: str,
    index_metadata: dict[str, Any],
    target_scoped: bool = False,
) -> dict[str, Any]:
    """Build the target-specific governance contract from one shared ledger.

    ``target_scoped`` (HAMCP-274 input_select, HAMCP-285 input_boolean) decides relevance
    by evidence about this target: an attributable coverage gap makes only its
    own automation relevant, consumers beyond the disclosure bound are counted
    and fenced by a coarse automation lock instead of refusing, and missing
    evidence never carries a positive physical-consequence label.  The
    default path is the reviewed v13 contract, byte for byte.
    """

    selector_diagnostics = _selector_authority_diagnostics(
        snapshot, entity_id=entity_id, target_scoped=target_scoped
    )

    automation_obligations = sorted(
        (
            item
            for item in snapshot.obligations
            if item.source_type in {"automation", "blueprint"}
        ),
        key=lambda item: obligation_fingerprint(item),
    )
    projected_pairs = [
        (
            _project_obligation(
                item,
                target_outcome=_obligation_targets_helper(item, entity_id),
            ),
            item,
        )
        for item in automation_obligations
    ]
    projected_pairs.sort(
        key=lambda pair: (
            pair[0]["target_projection_fingerprint"],
            pair[1].source_id,
            pair[1].config_path,
        )
    )
    projected = [item for item, _ in projected_pairs]
    relevant_pairs = [
        (item, obligation)
        for item, obligation in projected_pairs
        if item["target_outcome"]
        not in {"proven_target_exclusion", "proven_dependency_neutral"}
    ]
    non_relevant_pairs = [
        (item, obligation)
        for item, obligation in projected_pairs
        if item["target_outcome"]
        in {"proven_target_exclusion", "proven_dependency_neutral"}
    ]
    overflow_count = max(
        0, int(getattr(snapshot, "obligation_overflow_count", 0) or 0)
    )
    overflow_fingerprint = getattr(
        snapshot, "obligation_overflow_fingerprint", None
    )
    if overflow_count and not isinstance(overflow_fingerprint, str):
        overflow_fingerprint = stable_hash(
            {"count": overflow_count, "fingerprint": "unavailable"}
        )

    coverage_items = {
        item.source_type: item for item in snapshot.coverage
    }
    automation_coverage = coverage_items.get("automation")
    blueprint_coverage = coverage_items.get("blueprint")
    fresh = bool(
        index_metadata.get("freshness") == "current"
        and index_metadata.get("evidence_stale") is not True
        and index_metadata.get("invalidated") is not True
    )
    coverage_reasons: set[str] = set()
    # B39-136-R3b: the reviewed semantics only bind to a supported release.
    admission = home_assistant_version_admission(snapshot)
    if not admission["admitted"]:
        coverage_reasons.add(str(admission["reason_code"]))
    if snapshot.obligation_ledger_model not in {
        None,
        OBLIGATION_LEDGER_MODEL,
    }:
        coverage_reasons.add("obligation_ledger_model_unsupported")
    if not fresh:
        coverage_reasons.add("dependency_index_not_fresh")
    authoritative_automation_completeness = (
        automation_coverage.obligation_ledger_completeness
        if automation_coverage is not None
        and snapshot.obligation_ledger_model == OBLIGATION_LEDGER_MODEL
        and automation_coverage.obligation_ledger_completeness is not None
        else automation_coverage.completeness
        if automation_coverage is not None
        else None
    )
    authoritative_automation_failures = (
        automation_coverage.obligation_ledger_failed_item_count
        if automation_coverage is not None
        and snapshot.obligation_ledger_model == OBLIGATION_LEDGER_MODEL
        and automation_coverage.obligation_ledger_completeness is not None
        else automation_coverage.failed_item_count
        if automation_coverage is not None
        else 0
    )
    if (
        automation_coverage is None
        or authoritative_automation_completeness != "complete"
        or authoritative_automation_failures
    ):
        coverage_reasons.add("automation_inventory_incomplete")
    authoritative_blueprint_completeness = (
        blueprint_coverage.obligation_ledger_completeness
        if blueprint_coverage is not None
        and snapshot.obligation_ledger_model == OBLIGATION_LEDGER_MODEL
        and blueprint_coverage.obligation_ledger_completeness is not None
        else blueprint_coverage.completeness
        if blueprint_coverage is not None
        else None
    )
    authoritative_blueprint_failures = (
        blueprint_coverage.obligation_ledger_failed_item_count
        if blueprint_coverage is not None
        and snapshot.obligation_ledger_model == OBLIGATION_LEDGER_MODEL
        and blueprint_coverage.obligation_ledger_completeness is not None
        else blueprint_coverage.failed_item_count
        if blueprint_coverage is not None
        else 0
    )
    if (
        blueprint_coverage is None
        or authoritative_blueprint_completeness != "complete"
        or authoritative_blueprint_failures
    ):
        coverage_reasons.add("blueprint_inventory_incomplete")
    if snapshot.automation_read_failures:
        coverage_reasons.add("automation_configuration_read_failure")
    if overflow_count:
        coverage_reasons.add("obligation_ledger_truncated")
    if len(relevant_pairs) > MAX_RELEVANT_OBLIGATIONS:
        coverage_reasons.add("obligation_projection_limit_exceeded")
    if any(item["target_outcome"] == "coverage_failure" for item in projected):
        coverage_reasons.add("obligation_coverage_failure")
    if snapshot.obligation_ledger_model != OBLIGATION_LEDGER_MODEL and any(
        "exceeded the bounded index payload" in warning
        for item in snapshot.coverage
        for warning in item.warnings
    ):
        coverage_reasons.add("dependency_index_payload_truncated")

    attributable_sources: set[str] | None = None
    if target_scoped:
        attributable_sources = _attributable_coverage_sources(
            snapshot,
            projected_pairs=projected_pairs,
            automation_coverage=automation_coverage,
            automation_completeness=authoritative_automation_completeness,
            automation_failures=authoritative_automation_failures,
            blueprint_coverage=blueprint_coverage,
            blueprint_completeness=authoritative_blueprint_completeness,
            blueprint_failures=authoritative_blueprint_failures,
        )

    relevant: dict[str, set[str]] = _causal_automation_sources(
        snapshot, entity_id
    )
    exact_count = 0
    opaque_count = 0
    external_template_names: set[str] = set()
    external_template_opacity_count = 0
    for source_item, obligation in projected_pairs:
        outcome = source_item["target_outcome"]
        if outcome == "exact_dependency":
            exact_count += 1
            relevant.setdefault(obligation.source_id, set()).add(
                obligation.relation or "template_exact_dependency"
            )
        elif outcome == "bounded_semantic_opaque":
            opaque_count += 1
            relevant.setdefault(obligation.source_id, set()).add(
                "bounded_semantic_opaque"
            )
            if obligation.external_template_name:
                external_template_names.add(
                    obligation.external_template_name
                )
            if (
                obligation.external_template_name
                or obligation.obligation_kind.startswith(
                    "external_template_"
                )
            ):
                external_template_opacity_count += 1

    profiles_by_source = {
        item.source_id: item
        for item in snapshot.automation_action_profiles
    }
    unattributed_reasons = (
        coverage_reasons & _CONSERVATIVE_ALL_AUTOMATION_LOCK_REASONS
    )
    if attributable_sources is not None:
        unattributed_reasons -= _TARGET_ATTRIBUTABLE_COVERAGE_REASONS
    conservative_all_automations = bool(unattributed_reasons)
    if attributable_sources is not None and not conservative_all_automations:
        # Each counted gap belongs to a named automation: that automation is
        # genuinely opaque for this target, and no other one is implicated.
        for source_item, obligation in projected_pairs:
            if source_item["target_outcome"] == "coverage_failure":
                relevant.setdefault(obligation.source_id, set()).add(
                    "coverage_failure_consequence_scope"
                )
        for failure in snapshot.automation_read_failures:
            relevant.setdefault(failure.source_id, set()).add(
                "unreadable_consequence_scope"
            )
    if conservative_all_automations:
        for source_id in profiles_by_source:
            relevant.setdefault(source_id, set()).add(
                "conservative_consequence_scope"
            )
        for failure in snapshot.automation_read_failures:
            relevant.setdefault(failure.source_id, set()).add(
                "unreadable_consequence_scope"
            )

    if len(relevant) > MAX_RELEVANT_AUTOMATIONS:
        coverage_reasons.add("relevant_automation_limit_exceeded")
    downstream_profiles: list[dict[str, Any]] = []
    observed_consequence = "none"
    consumer_disclosure: dict[str, Any] = {}
    if target_scoped:
        (
            downstream_profiles,
            observed_consequence,
            profile_failures,
            consumer_disclosure,
        ) = _target_scoped_consumers(relevant, profiles_by_source)
        coverage_reasons.update(profile_failures)
    for source_id in (
        () if target_scoped else sorted(relevant)[:MAX_RELEVANT_AUTOMATIONS]
    ):
        profile, failure = _project_downstream_profile(
            source_id=source_id,
            relationships=relevant[source_id],
            profile=profiles_by_source.get(source_id),
        )
        downstream_profiles.append(profile)
        if failure:
            coverage_reasons.add(failure)
        consequence = str(profile["physical_consequence"])
        if _CONSEQUENCE_RANK.get(consequence, 1) > _CONSEQUENCE_RANK.get(
            observed_consequence, 0
        ):
            observed_consequence = consequence

    # Bounded but incomplete effect semantics are transparent elevated evidence,
    # not an inventory failure.  Missing, clipped, or unlockable profiles are
    # coverage failures because their effect/lock scope cannot be bounded.
    coverage_complete = not coverage_reasons
    if coverage_complete and opaque_count:
        semantic_precision = "bounded_opaque"
    elif coverage_complete:
        semantic_precision = "exact"
    else:
        semantic_precision = "coverage_failure"
    group_hold = (
        _group_membership_hold(snapshot, entity_id) if target_scoped else None
    )
    evidence_complete = bool(
        coverage_complete and not opaque_count and group_hold is None
    )
    if not evidence_complete and observed_consequence == "none":
        observed_consequence = "unknown"

    resource_ids = sorted(
        {
            item["automation_resource_id"]
            for item in downstream_profiles
            if isinstance(item.get("automation_resource_id"), str)
        },
        key=lambda item: item.encode("utf-8"),
    )
    execution_block_reasons = set(
        coverage_reasons & _EXECUTION_BLOCKING_COVERAGE_REASONS
    )
    coarse_fence_reasons: set[str] = set()
    if len(relevant) > MAX_RELEVANT_AUTOMATIONS:
        (coarse_fence_reasons if target_scoped else execution_block_reasons).add(
            "helper_lock_graph_resource_limit_exceeded"
        )
    if len(resource_ids) != len(downstream_profiles) or (
        target_scoped and consumer_disclosure.get("lock_identity_unavailable")
    ):
        (coarse_fence_reasons if target_scoped else execution_block_reasons).add(
            "automation_lock_identity_unavailable"
        )
    if target_scoped and conservative_all_automations:
        # Unattributable gaps can hide an automation the scan never named;
        # per-automation locks cannot cover it, the domain fence can.
        coarse_fence_reasons.add("unattributable_coverage_failure")
    if group_hold is not None:
        # A group consumer is not named, so it cannot be locked by name.
        coarse_fence_reasons.add(group_hold["reason_code"])
    execution_block_reason_codes = _bounded_reason_codes(
        execution_block_reasons
    )
    execution_contract_complete = not execution_block_reason_codes
    selector_uncertainty = [
        reason
        for diagnostic in selector_diagnostics
        for reason in diagnostic.get("failure_reason_codes", [])
    ]
    consequence_uncertainty_reason_codes = _bounded_reason_codes(
        coverage_reasons,
        selector_uncertainty,
        (["opaque_downstream_obligations"] if opaque_count else []),
        ([group_hold["reason_code"]] if group_hold is not None else []),
    )
    execution_eligible = execution_contract_complete
    lock_projection = {
        "exact_helper_dependency": True,
        # This field describes conservative evidence, not the unconditional
        # shared execution stability fence.  Exact/excluded terminals remain
        # semantically clean, while operational helper execution separately
        # holds the unconstrained key so an uncertain configuration mutation
        # cannot race the final refresh and dispatch boundary.
        "conservative_helper_dependency": bool(
            opaque_count or not coverage_complete or group_hold is not None
        ),
        "automation_resource_ids": resource_ids,
        "custom_template_reload": bool(
            external_template_opacity_count
            or conservative_all_automations
            or snapshot.automation_read_failures
            or not coverage_complete
        ),
    }
    if target_scoped:
        # HAMCP-274 D: when the exact consumer set cannot be held lock by
        # lock, F3 holds ``reload:automation`` exclusively.  Every automation
        # configuration mutation and reload takes that key, so the coarse
        # fence over-locks and never under-locks.
        lock_projection["coarse_automation_fence"] = bool(coarse_fence_reasons)
        lock_projection["coarse_automation_fence_reason_codes"] = (
            _bounded_reason_codes(coarse_fence_reasons)
        )
    retained_obligations = [
        item
        for item, _ in relevant_pairs[:MAX_RELEVANT_OBLIGATIONS]
    ]
    non_relevant_fingerprints = sorted(
        stable_hash(_non_relevant_obligation_material(item))
        for item, _ in non_relevant_pairs
    )
    non_relevant_fingerprint = stable_hash(non_relevant_fingerprints)
    downstream_profiles.sort(key=lambda item: item["automation_id"])
    consequential_ids = [
        item["automation_id"]
        for item in downstream_profiles
        if item["physical_consequence"] in {"direct", "safety_critical"}
    ]
    material = {
        "model": HELPER_DEPENDENCY_RISK_MODEL,
        "obligation_ledger_model": (
            snapshot.obligation_ledger_model or OBLIGATION_LEDGER_MODEL
        ),
        "entity_id": entity_id,
        "completeness": (
            "complete" if coverage_complete else "failed"
        ),
        "coverage_complete": coverage_complete,
        "semantic_precision": semantic_precision,
        "evidence_complete": evidence_complete,
        "consequence_evidence_complete": evidence_complete,
        "execution_contract_complete": execution_contract_complete,
        "execution_block_reason_codes": execution_block_reason_codes,
        "consequence_uncertainty_reason_codes": (
            consequence_uncertainty_reason_codes
        ),
        "owner_decision_required": bool(
            not evidence_complete or observed_consequence != "none"
        ),
        "execution_eligible": execution_eligible,
        "physical_consequence": observed_consequence,
        "relevant_downstream_object_ids": [
            item["automation_id"] for item in downstream_profiles
        ],
        "downstream_automation_resource_ids": resource_ids,
        "consequential_downstream_object_ids": consequential_ids,
        "downstream_profiles": downstream_profiles,
        "exact_dependency_obligation_count": exact_count,
        "opaque_obligation_count": opaque_count,
        "coverage_failure_count": len(coverage_reasons),
        "coverage_failure_reason_codes": sorted(coverage_reasons),
        "obligation_evidence": retained_obligations,
        "retained_obligation_count": len(retained_obligations),
        "non_relevant_obligation_count": len(non_relevant_pairs),
        "proven_target_exclusion_obligation_count": sum(
            item["target_outcome"] == "proven_target_exclusion"
            for item, _ in non_relevant_pairs
        ),
        "proven_dependency_neutral_obligation_count": sum(
            item["target_outcome"] == "proven_dependency_neutral"
            for item, _ in non_relevant_pairs
        ),
        "non_relevant_obligation_fingerprint": (
            non_relevant_fingerprint
        ),
        "non_relevant_obligations_compacted": bool(non_relevant_pairs),
        "obligation_overflow_count": overflow_count,
        "obligation_overflow_fingerprint": overflow_fingerprint,
        "semantic_registry_versions": sorted(
            {item.semantic_registry_version for item in automation_obligations}
        ),
        "semantic_registry_fingerprints": sorted(
            {
                item.semantic_registry_fingerprint
                for item in automation_obligations
            }
        ),
        "external_template_names": sorted(external_template_names),
        "external_template_opacity_count": (
            external_template_opacity_count
        ),
        "dependency_lock_projection": lock_projection,
        **_version_admission_material(admission),
        "truncated": bool(
            overflow_count or len(relevant_pairs) > MAX_RELEVANT_OBLIGATIONS
        ),
    }
    if target_scoped:
        material.update(
            {
                "relevance_model": "target_scoped_evidence",
                "coverage_failure_attribution": (
                    "conservative_all"
                    if conservative_all_automations
                    else "target_scoped"
                ),
                "unattributed_coverage_reason_codes": _bounded_reason_codes(
                    unattributed_reasons
                ),
                "relevant_obligation_count": len(relevant_pairs),
                "unrelated_selector_count": max(
                    0,
                    len(getattr(snapshot, "label_selector_authority", {}))
                    - len(selector_diagnostics),
                ),
                **consumer_disclosure,
            }
        )
        material.pop("lock_identity_unavailable", None)
        if group_hold is not None:
            material["group_membership_hold"] = group_hold
    return {
        **material,
        "selector_authority_diagnostics": selector_diagnostics,
        "selector_authority_diagnostic_count": len(
            selector_diagnostics
        ),
        "selector_authority_diagnostic_fingerprint": stable_hash(
            selector_diagnostics
        ),
        # Retain additive legacy projections for existing clients and tests.
        "target_relevant_dynamic_reference_count": opaque_count,
        "target_relevant_dynamic_reference_fingerprints": [
            item["target_projection_fingerprint"]
            for item in retained_obligations
            if item["target_outcome"] == "bounded_semantic_opaque"
        ],
        "resolved_dynamic_reference_evidence": [],
        "resolved_target_dynamic_reference_count": exact_count,
        "unresolved_dynamic_reference_count": opaque_count,
        "unrelated_dynamic_reference_count": sum(
            item["target_outcome"] == "proven_target_exclusion"
            for item, _ in non_relevant_pairs
        ),
        "unreadable_automation_count": len(snapshot.automation_read_failures),
        "unreadable_automation_ids": sorted(
            {
                _safe_automation_identity(item.source_id, item.source_entity_id)
                for item in snapshot.automation_read_failures
            }
        ),
        "unreadable_automation_fingerprint": stable_hash(
            [
                (item.source_id, item.source_entity_id, item.reason_code)
                for item in snapshot.automation_read_failures
            ]
        ),
        "dynamic_reference_overflow_count": 0,
        "dynamic_reference_overflow_fingerprint": None,
        "dynamic_evaluation_overflow_count": 0,
        "dynamic_evaluation_overflow_fingerprint": None,
        "dynamic_resolution_reason_codes": [],
        "coverage_diagnostics": [
            {
                "source_type": item.source_type,
                "completeness": item.completeness,
                "failed_item_count": item.failed_item_count,
                "warning_count": len(item.warnings),
                "obligation_ledger_completeness": (
                    item.obligation_ledger_completeness
                ),
                "obligation_ledger_failed_item_count": (
                    item.obligation_ledger_failed_item_count
                ),
            }
            for item in snapshot.coverage
            if item.source_type in {"automation", "blueprint"}
        ],
        "evidence_fingerprint": stable_hash(material),
    }


def _bounded_sources(
    snapshot: DependencyIndexSnapshot, known_secrets: tuple[str, ...]
) -> dict[str, Any]:
    """Every automation, blueprint and script whose analysis hit a bound.

    HAMCP-226 (HAAC-E002a): listed whatever the target, because any of them
    could write the helper. Disclosure only: the entries are not approval
    material and are outside ``evidence_fingerprint``. Each entry is screened
    as it is built; the whole disclosure is screened again as a backstop
    (HAMCP-226/228 review 1, H1).

    HAMCP-308 (Q-C4a = A): ``bound_cause`` and ``extraction_reason`` are
    left out here, so the binding, the plan baseline and the plan hash stay
    as they were. The read tools show them; approval material changes only
    by a deliberate decision.
    """

    scripts = getattr(snapshot, "script_diagnostics", None)
    visible = scripts.visible() if scripts is not None else None
    public = bounded_source_entries(
        (
            *snapshot.obligations,
            *(getattr(visible, "bounded_obligations", ()) if visible is not None else ()),
        ),
        known_secrets=known_secrets,
    ).public()
    public["bounded_sources"] = [
        {key: value for key, value in entry.items() if key not in _READ_ONLY_ENTRY_KEYS}
        for entry in public["bounded_sources"]
    ]
    return screen_envelope(public, known_secrets)[0]


# HAMCP-308: bounded-source entry fields shown by the read tools only.
_READ_ONLY_ENTRY_KEYS = frozenset({"bound_cause", "extraction_reason"})


# B39-136-R3b: reason codes for the runtime version admission gate.  Three
# situations are distinguishable because they call for different operator
# action: upgrade/downgrade Home Assistant, restore connectivity, or
# investigate a malformed response.
VERSION_UNSUPPORTED_REASON = "home_assistant_version_unsupported"
VERSION_UNAVAILABLE_REASON = "home_assistant_version_unavailable"
VERSION_UNREADABLE_REASON = "home_assistant_version_unreadable"


def home_assistant_version_admission(
    snapshot: DependencyIndexSnapshot,
) -> dict[str, Any]:
    """Admit or refuse the reviewed semantics for the connected release.

    Compiled releases retain their existing contract. Other exact releases
    require current in-memory evidence from the reviewed Core authority that
    owned this scan. This remains additional to source fences, freshness and
    the compatibility/execution split; it grants no dispatch authority.
    """

    supported = supported_home_assistant_versions()
    observed = getattr(snapshot, "home_assistant_version", None)
    status = str(
        getattr(snapshot, "home_assistant_version_status", "unavailable")
    )
    evidence = getattr(snapshot, "semantic_evidence", None)
    reviewed = isinstance(evidence, ReviewedCoreSemantics) and evidence.matches(observed)
    if status == "observed":
        if isinstance(observed, str) and observed:
            admitted = reviewed or (evidence is None and observed in supported)
            reason = None if admitted else VERSION_UNSUPPORTED_REASON
        else:
            # Claimed observed but carries no version: the field is the
            # problem, not connectivity.
            admitted, reason = False, VERSION_UNREADABLE_REASON
    elif status == "unreadable":
        admitted, reason = False, VERSION_UNREADABLE_REASON
    else:
        admitted, reason = False, VERSION_UNAVAILABLE_REASON
    result = {
        "admitted": admitted,
        "observed_version": observed if status == "observed" else None,
        "observation_status": status,
        "supported_versions": list(supported),
        "reason_code": reason,
    }
    # Do not churn existing compiled-version approval material. The uncompiled
    # path binds the stable contracts, never its operational generation/lease.
    if reviewed and observed not in supported:
        result["reviewed_core_semantics"] = evidence.material()
    return result


def _version_admission_material(admission: dict[str, Any]) -> dict[str, Any]:
    """Return the admission facts bound into evidence and its fingerprint."""

    result = {
        "home_assistant_version_admitted": bool(admission["admitted"]),
        "home_assistant_version_observed": admission["observed_version"],
        "home_assistant_version_observation_status": (
            admission["observation_status"]
        ),
        "home_assistant_supported_versions": list(
            admission["supported_versions"]
        ),
    }
    if "reviewed_core_semantics" in admission:
        result["reviewed_core_semantics"] = dict(admission["reviewed_core_semantics"])
    return result


def build_helper_dependency_risk_binding(
    snapshot: DependencyIndexSnapshot,
    *,
    entity_id: str,
    index_metadata: dict[str, Any],
    target_scoped: bool = False,
) -> dict[str, Any]:
    """Build one normalized, bounded, target-specific approval binding."""

    if (
        target_scoped
        or snapshot.obligation_ledger_model is not None
        or snapshot.obligations
        or getattr(snapshot, "obligation_overflow_count", 0)
    ):
        return _build_obligation_binding(
            snapshot,
            entity_id=entity_id,
            index_metadata=index_metadata,
            target_scoped=target_scoped,
        )

    selector_diagnostics = _selector_authority_diagnostics(
        snapshot, entity_id=entity_id
    )

    sources = _causal_automation_sources(snapshot, entity_id)
    profiles_by_source = {
        item.source_id: item
        for item in snapshot.automation_action_profiles
    }
    dynamic_reference_overflow_count = max(
        0,
        int(
            getattr(
                snapshot, "dynamic_reference_overflow_count", 0
            )
            or 0
        ),
    )
    dynamic_reference_overflow_fingerprint = getattr(
        snapshot, "dynamic_reference_overflow_fingerprint", None
    )
    if dynamic_reference_overflow_count and not isinstance(
        dynamic_reference_overflow_fingerprint, str
    ):
        dynamic_reference_overflow_fingerprint = stable_hash(
            {
                "count": dynamic_reference_overflow_count,
                "state": "fingerprint_unavailable",
            }
        )
    resolved_dynamic_evidence = sorted(
        (
            _resolved_dynamic_reference_evidence(
                item, snapshot=snapshot, entity_id=entity_id
            )
            for item in snapshot.dynamic_references
            if item.source_type == "automation"
        ),
        key=lambda item: item["evidence_fingerprint"],
    )
    retained_dynamic_evidence: list[dict[str, Any]] = []
    omitted_dynamic_evidence: list[dict[str, Any]] = []
    retained_candidate_count = 0
    for item in resolved_dynamic_evidence:
        candidate_count = len(item["candidate_entity_ids"])
        if (
            len(retained_dynamic_evidence)
            >= MAX_DYNAMIC_REFERENCES_EVALUATED
            or retained_candidate_count + candidate_count
            > MAX_TOTAL_RESOLVED_CANDIDATES
        ):
            omitted_dynamic_evidence.append(item)
            continue
        retained_dynamic_evidence.append(item)
        retained_candidate_count += candidate_count
    dynamic_evaluation_overflow = len(omitted_dynamic_evidence)
    dynamic_evaluation_overflow_fingerprint = (
        stable_hash(
            [
                item["evidence_fingerprint"]
                for item in omitted_dynamic_evidence
            ]
        )
        if dynamic_evaluation_overflow
        else None
    )
    resolved_dynamic_evidence = retained_dynamic_evidence
    for item in resolved_dynamic_evidence:
        if item["target_membership"] == "included":
            sources.setdefault(item["source_id"], set()).add(
                "template_dynamic_candidate"
            )
    relevant_source_ids = sorted(sources)
    truncated = bool(
        len(relevant_source_ids) > MAX_RELEVANT_AUTOMATIONS
        or dynamic_reference_overflow_count
        or dynamic_evaluation_overflow
    )
    selected_source_ids = relevant_source_ids[:MAX_RELEVANT_AUTOMATIONS]
    relevant_dynamic = [
        item
        for item in resolved_dynamic_evidence
        if item["target_membership"] == "unresolved"
    ]
    dynamic_fingerprints, dynamic_truncated = (
        _bounded_dynamic_fingerprints(relevant_dynamic)
    )
    truncated = truncated or dynamic_truncated
    automation_coverage = next(
        (
            item
            for item in snapshot.coverage
            if item.source_type == "automation"
        ),
        None,
    )
    automation_source_unavailable = bool(
        automation_coverage is None
        or automation_coverage.completeness
        in {"unavailable", "unsupported"}
    )
    coverage_failed_count = (
        automation_coverage.failed_item_count
        if automation_coverage is not None
        else 0
    )
    (
        unreadable_automation_ids,
        unreadable_automation_count,
        unreadable_automation_fingerprint,
        unreadable_automations_clipped,
    ) = _bounded_unreadable_automation_evidence(
        snapshot, coverage_failed_count
    )
    automation_read_uncertainty = unreadable_automation_count > 0
    index_payload_truncated = any(
        "exceeded the bounded index payload" in warning
        for item in snapshot.coverage
        for warning in item.warnings
    )
    fresh = (
        index_metadata.get("freshness") == "current"
        and index_metadata.get("evidence_stale") is not True
        and index_metadata.get("invalidated") is not True
    )

    downstream_profiles: list[dict[str, Any]] = []
    missing_profile = False
    profile_incomplete = False
    observed_consequence = "none"
    for source_id in selected_source_ids:
        profile = profiles_by_source.get(source_id)
        resource_id = _safe_automation_resource_identity(
            source_id,
            profile.source_entity_id if profile is not None else None,
        )
        if profile is None:
            missing_profile = True
            identity = _safe_automation_identity(source_id, None)
            projected = {
                "automation_id": identity,
                "automation_resource_id": resource_id,
                "relationships": sorted(sources[source_id]),
                "physical_consequence": "unknown",
                "complete": False,
                "truncated": False,
                "action_domains": [],
                "services": [],
                "reason_codes": ["action_profile_unavailable"],
                "effect_projection_model": "unavailable",
                "effect_targets": [],
                "effect_data": [],
                "effect_structure_fingerprint": stable_hash(
                    {"source_id": source_id, "structure": "unavailable"}
                ),
                "effect_projection_fingerprint": stable_hash(
                    {"source_id": source_id, "effect": "unavailable"}
                ),
                "effect_projection_clipped": False,
                "profile_fingerprint": stable_hash(
                    {"source_id": source_id, "missing": True}
                ),
            }
        else:
            identity = _safe_automation_identity(
                profile.source_id, profile.source_entity_id
            )
            projected = {
                "automation_id": identity,
                "automation_resource_id": resource_id,
                "relationships": sorted(sources[source_id]),
                "physical_consequence": profile.physical_consequence,
                "complete": profile.complete,
                "truncated": profile.truncated,
                "action_domains": list(profile.action_domains),
                "services": list(profile.services),
                "reason_codes": list(profile.reason_codes),
                "effect_projection_model": (
                    profile.effect_projection_model
                ),
                "effect_targets": list(profile.effect_targets),
                "effect_data": list(profile.effect_data),
                "effect_structure_fingerprint": (
                    profile.effect_structure_fingerprint
                ),
                "effect_projection_fingerprint": (
                    profile.effect_projection_fingerprint
                ),
                "effect_projection_clipped": (
                    profile.effect_projection_clipped
                ),
                "profile_fingerprint": profile.evidence_fingerprint,
            }
            profile_incomplete = bool(
                profile_incomplete
                or not profile.complete
                or resource_id is None
            )
            truncated = truncated or profile.truncated
            if _CONSEQUENCE_RANK.get(
                profile.physical_consequence, 1
            ) > _CONSEQUENCE_RANK.get(observed_consequence, 0):
                observed_consequence = profile.physical_consequence
        downstream_profiles.append(projected)

    truncated = truncated or unreadable_automations_clipped
    # B39-136-R3b: the legacy projection is reached for pre-ledger snapshots
    # and still claims the current model, so it takes the same admission gate.
    # No binding path may escape it.
    legacy_admission = home_assistant_version_admission(snapshot)
    evidence_complete = bool(
        legacy_admission["admitted"]
        and fresh
        and not relevant_dynamic
        and not missing_profile
        and not profile_incomplete
        and not truncated
        and not automation_source_unavailable
        and not automation_read_uncertainty
        and not index_payload_truncated
    )
    if not evidence_complete and observed_consequence == "none":
        observed_consequence = "unknown"
    if truncated:
        completeness = "truncated"
    elif evidence_complete:
        completeness = "complete"
    elif automation_source_unavailable:
        completeness = "unsupported"
    elif not fresh:
        completeness = "stale"
    else:
        completeness = "partial"

    downstream_profiles.sort(key=lambda item: item["automation_id"])
    relevant_ids = [
        item["automation_id"] for item in downstream_profiles
    ]
    resource_ids = sorted(
        {
            item["automation_resource_id"]
            for item in downstream_profiles
            if isinstance(item.get("automation_resource_id"), str)
        }
    )
    consequential_ids = [
        item["automation_id"]
        for item in downstream_profiles
        if item["physical_consequence"]
        in {"direct", "safety_critical"}
    ]
    material = {
        "model": HELPER_DEPENDENCY_RISK_MODEL,
        "entity_id": entity_id,
        "completeness": completeness,
        "evidence_complete": evidence_complete,
        "consequence_evidence_complete": evidence_complete,
        "coverage_complete": evidence_complete,
        "semantic_precision": (
            "exact" if evidence_complete else "coverage_failure"
        ),
        "execution_contract_complete": evidence_complete,
        "execution_block_reason_codes": (
            [] if evidence_complete else ["legacy_lock_graph_incomplete"]
        ),
        "consequence_uncertainty_reason_codes": (
            [] if evidence_complete else ["legacy_evidence_incomplete"]
        ),
        "owner_decision_required": bool(
            not evidence_complete or observed_consequence != "none"
        ),
        "execution_eligible": evidence_complete,
        "physical_consequence": observed_consequence,
        "relevant_downstream_object_ids": relevant_ids,
        "downstream_automation_resource_ids": resource_ids,
        "consequential_downstream_object_ids": consequential_ids,
        "downstream_profiles": downstream_profiles,
        "target_relevant_dynamic_reference_count": len(
            relevant_dynamic
        ),
        "target_relevant_dynamic_reference_fingerprints": (
            dynamic_fingerprints
        ),
        "resolved_dynamic_reference_evidence": [
            {
                key: value
                for key, value in item.items()
                if key != "source_id"
            }
            for item in resolved_dynamic_evidence
        ],
        "resolved_target_dynamic_reference_count": sum(
            item["target_membership"] == "included"
            for item in resolved_dynamic_evidence
        ),
        "unresolved_dynamic_reference_count": len(relevant_dynamic),
        "unreadable_automation_count": unreadable_automation_count,
        "unreadable_automation_ids": unreadable_automation_ids,
        "unreadable_automation_fingerprint": (
            unreadable_automation_fingerprint
        ),
        "dynamic_reference_overflow_count": (
            dynamic_reference_overflow_count
        ),
        "dynamic_reference_overflow_fingerprint": (
            dynamic_reference_overflow_fingerprint
        ),
        "dynamic_evaluation_overflow_count": (
            dynamic_evaluation_overflow
        ),
        "dynamic_evaluation_overflow_fingerprint": (
            dynamic_evaluation_overflow_fingerprint
        ),
        "dynamic_resolution_reason_codes": (
            ["dynamic_reference_resolution_limit_exceeded"]
            if dynamic_evaluation_overflow
            or any(
                item["truncated"]
                for item in resolved_dynamic_evidence
            )
            else []
        ),
        "opaque_obligation_count": 0,
        "coverage_failure_count": 0 if evidence_complete else 1,
        "coverage_failure_reason_codes": (
            []
            if evidence_complete
            else sorted(
                {"legacy_evidence_incomplete"}
                | (
                    set()
                    if legacy_admission["admitted"]
                    else {str(legacy_admission["reason_code"])}
                )
            )
        ),
        "obligation_evidence": [],
        "obligation_overflow_count": 0,
        "obligation_overflow_fingerprint": None,
        "semantic_registry_versions": [],
        "semantic_registry_fingerprints": [],
        "external_template_names": [],
        "dependency_lock_projection": {
            "exact_helper_dependency": True,
            "conservative_helper_dependency": True,
            "automation_resource_ids": resource_ids,
            "custom_template_reload": False,
        },
        **_version_admission_material(legacy_admission),
        "truncated": truncated,
    }
    return {
        **material,
        "selector_authority_diagnostics": selector_diagnostics,
        "selector_authority_diagnostic_count": len(
            selector_diagnostics
        ),
        "selector_authority_diagnostic_fingerprint": stable_hash(
            selector_diagnostics
        ),
        "unrelated_dynamic_reference_count": max(
            0,
            sum(
                item["target_membership"] == "excluded"
                for item in resolved_dynamic_evidence
            ),
        ),
        "coverage_diagnostics": [
            {
                "source_type": item.source_type,
                "completeness": item.completeness,
                "failed_item_count": item.failed_item_count,
                "warning_count": len(item.warnings),
            }
            for item in snapshot.coverage
            if item.source_type in {"automation", "blueprint"}
        ],
        "evidence_fingerprint": stable_hash(material),
    }


class HelperDependencyRiskService:
    """Read target-specific risk from the shared dependency index."""

    def __init__(
        self,
        index: DependencyIndex,
        *,
        binding_builder: Any = None,
    ):
        self.index = index
        # HAMCP-145: a domain reader supplies its own builder; without one
        # the unchanged v13 base builder is resolved at each call, exactly as
        # before.  HAMCP-285: the runtime input_boolean reader supplies the
        # target-scoped v14 builder.
        self.binding_builder = binding_builder

    async def assess(
        self,
        entity_id: str,
        *,
        refresh: bool = True,
        fenced: bool = False,
    ) -> dict[str, Any]:
        """Read target-specific risk, optionally behind a governed fence.

        An ordinary ``refresh`` request means "ensure current evidence": a
        committed, non-invalidated snapshot inside the soft TTL is reused.
        This lets an explicit dependency refresh and the plans immediately
        following it bind one immutable generation instead of silently
        replacing the acceptance evidence for every target.  Missing, stale,
        or invalidated evidence still forces a rebuild.

        ``fenced`` is used by the post-lock preflight, which runs only after
        the complete lock set is held.  It opens a source-read fence and
        accepts only evidence from a scan that started after it, so a build
        that began before the lock cannot satisfy the final check.
        """

        fence: int | None = None
        try:
            if fenced:
                fence = self.index.open_source_fence(
                    "governed_helper_preflight"
                )
            active_identity_reader = getattr(
                self.index, "active_identity", None
            )
            current_snapshot = False
            if callable(active_identity_reader) and not fenced:
                try:
                    current_snapshot = bool(
                        active_identity_reader().get("current") is True
                    )
                except Exception:
                    # Identity uncertainty cannot authorize cache reuse.
                    current_snapshot = False
            effective_refresh = bool(
                refresh and (fenced or not current_snapshot)
            )
            snapshot, rebuilt, lookup_duration_ms = await self.index.get(
                refresh=effective_refresh, min_source_epoch=fence
            )
            metadata = self.index.evidence_metadata(snapshot)
            if (
                refresh
                and not fenced
                and current_snapshot
                and metadata.get("freshness") != "current"
            ):
                # The soft TTL or invalidation boundary may race the identity
                # check above.  Reusing a previously current generation is
                # allowed; binding a generation that became stale during that
                # decision is not.
                (
                    snapshot,
                    followup_rebuilt,
                    followup_lookup_ms,
                ) = await self.index.get(refresh=True)
                rebuilt = bool(rebuilt or followup_rebuilt)
                lookup_duration_ms += followup_lookup_ms
                metadata = self.index.evidence_metadata(snapshot)
        except Exception as exc:
            return {
                "binding": _failed_binding(entity_id, "failed"),
                "provenance": {
                    "provider": "dependency_index",
                    "completeness": "failed",
                    "failure_category": client_error_category(exc),
                    "fallback": "none",
                    "fallback_occurred": False,
                },
            }
        binding = (self.binding_builder or build_helper_dependency_risk_binding)(
            snapshot,
            entity_id=entity_id,
            index_metadata=metadata,
        )
        # Persist the exact immutable index identity used for this target
        # classification.  Generation is operational provenance rather than
        # approval material (a fenced refresh may reproduce identical
        # semantics under a new generation), while the target-scoped evidence
        # fingerprint remains the dispatch authority.
        binding["dependency_index_generation"] = snapshot.generation
        binding["dependency_index_fingerprint"] = snapshot.fingerprint
        binding["dependency_index_source_epoch"] = snapshot.source_epoch
        secret = getattr(getattr(self.index, "provider", None), "secret", "")
        binding.update(
            _bounded_sources(
                snapshot, (secret,) if isinstance(secret, str) and secret else ()
            )
        )
        return {
            "binding": binding,
            "provenance": {
                "provider": "dependency_index",
                "completeness": binding["completeness"],
                "generation": snapshot.generation,
                "fingerprint": snapshot.fingerprint,
                "built_at": snapshot.built_at,
                "freshness": metadata.get("freshness"),
                "evidence_age_seconds": metadata.get(
                    "evidence_age_seconds"
                ),
                "refreshed": rebuilt,
                "source_epoch": snapshot.source_epoch,
                "fenced": fence is not None,
                # B39-136-R3b: the gate's decision travels with the same
                # provenance R2 and R5 already populate, so a refusal is
                # visible rather than an internal silence.
                "home_assistant_version": binding.get(
                    "home_assistant_version_observed"
                ),
                "home_assistant_version_status": binding.get(
                    "home_assistant_version_observation_status"
                ),
                "home_assistant_version_admitted": binding.get(
                    "home_assistant_version_admitted"
                ),
                "lookup_duration_ms": round(lookup_duration_ms, 3),
                "fallback": "none",
                "fallback_occurred": False,
            },
        }


async def read_runtime_helper_dependency_risk(
    entity_id: str, *, refresh: bool = True, fenced: bool = False
) -> dict[str, Any]:
    """Read the runtime input_boolean binding (HAMCP-285: target-scoped v14)."""

    from .input_boolean_dependency import read_input_boolean_dependency_risk

    return await read_input_boolean_dependency_risk(
        entity_id, refresh=refresh, fenced=fenced
    )


def helper_consumers_disclosed(binding: dict[str, Any]) -> bool:
    """Whether a target-scoped binding names a relevant consumer (HAMCP-274).

    Only the input_select v2 and input_boolean v14 bindings state
    ``relevance_model``; every older helper binding keeps its shipped
    classification.
    """
    count = binding.get("relevant_consumer_count")
    return (
        binding.get("relevance_model") == "target_scoped_evidence"
        and isinstance(count, int)
        and not isinstance(count, bool)
        and count > 0
    )


def helper_dependency_risk_assessment(
    evidence: dict[str, Any],
) -> ChangeRiskAssessment:
    binding = evidence.get("binding")
    provenance = evidence.get("provenance")
    if not isinstance(binding, dict) or not isinstance(provenance, dict):
        binding = _failed_binding("input_boolean.unknown", "failed")
        provenance = {
            "provider": "dependency_index",
            "completeness": "failed",
        }
    complete = binding.get("consequence_evidence_complete") is True
    eligible = binding.get("execution_contract_complete") is True
    precision = str(binding.get("semantic_precision", "exact"))
    consequence = binding.get("physical_consequence")
    if eligible and consequence == "none" and helper_consumers_disclosed(binding):
        level = RiskLevel.MEDIUM
        reasons = [
            "Bounded dependency evidence names relevant downstream consumers of this helper; none has a physical consequence."
        ]
        warnings = [
            "Review the named consumers and how each references the helper before approval."
        ]
    elif eligible and consequence == "none":
        level = RiskLevel.LOW
        reasons = [
            (
                "Bounded opaque dependency evidence found only proven-benign downstream effects."
                if precision == "bounded_opaque"
                else "Complete bounded dependency evidence found no consequential downstream automation path."
            ),
        ]
        warnings: list[str] = (
            [
                "Semantic opacity remains approval-bound and requires conservative dependency locks."
            ]
            if precision == "bounded_opaque"
            else []
        )
    elif eligible:
        level = RiskLevel.HIGH
        reasons = (
            [
                "Consequence evidence is incomplete or semantically opaque; downstream household effects remain unknown."
            ]
            if not complete
            else [
                "Complete bounded dependency evidence found a materially consequential downstream automation path."
            ]
        )
        warnings = (
            [
                "The exact helper dispatch contract is executable only after an owner accepts the disclosed consequence uncertainty and conservative locks."
            ]
            if not complete
            else [
                "The exact helper dispatch contract requires an owner decision because the downstream consequence is material."
            ]
        )
    else:
        level = RiskLevel.HIGH
        codes = set(binding.get("coverage_failure_reason_codes") or [])
        observed_version = binding.get("home_assistant_version_observed")
        supported_versions = (
            binding.get("home_assistant_supported_versions") or []
        )
        supported_text = ", ".join(str(item) for item in supported_versions)
        if precision == "bounded_opaque" and not codes:
            reasons = [
                "Target-capable dependency semantics remain unresolved, so the helper plan is not execution-eligible.",
            ]
            warnings = [
                "Resolve the opaque dependency evidence and create a fresh plan before approval or dispatch.",
            ]
        elif VERSION_UNSUPPORTED_REASON in codes:
            # State both sides plainly: the operator needs to know which
            # release is running and which the semantics were reviewed for.
            reasons = [
                "Home Assistant "
                f"{observed_version} is running, and the reviewed template "
                f"semantics cover only {supported_text}."
            ]
            warnings = [
                "Dependency evidence is not execution-authoritative on an "
                "unsupported Home Assistant release. No change was attempted.",
            ]
        elif VERSION_UNREADABLE_REASON in codes:
            reasons = [
                "The Home Assistant version could not be determined from the "
                "configuration response, so the reviewed template semantics "
                "cannot be bound to the connected instance.",
            ]
            warnings = [
                "No change was attempted. Reviewed releases are "
                f"{supported_text}.",
            ]
        elif VERSION_UNAVAILABLE_REASON in codes:
            reasons = [
                "The connected Home Assistant version could not be read, so "
                "the reviewed template semantics cannot be bound to the "
                "instance.",
            ]
            warnings = [
                "No change was attempted. Restore Home Assistant "
                f"connectivity and retry. Reviewed releases are "
                f"{supported_text}.",
            ]
        else:
            reasons = [
                "Dependency evidence coverage failed, so execution scope cannot be bounded.",
            ]
            warnings = [
                "Fresh bounded dependency coverage is required before approval or dispatch.",
            ]
    risk_evidence = [
        {
            "field": "operation",
            "trigger": "exact_input_boolean_state",
        },
        {
            "field": "dependency_index",
            "trigger": "helper_dependency_risk_evidence",
            "completeness": str(binding.get("completeness")),
            "coverage_complete": bool(
                binding.get("coverage_complete", complete)
            ),
            "semantic_precision": precision,
            "opaque_obligation_count": int(
                binding.get("opaque_obligation_count", 0) or 0
            ),
            "coverage_failure_count": int(
                binding.get("coverage_failure_count", 0) or 0
            ),
            "execution_contract_complete": bool(
                binding.get("execution_contract_complete")
            ),
            "execution_block_reason_codes": list(
                binding.get("execution_block_reason_codes") or []
            ),
            "consequence_evidence_complete": bool(
                binding.get("consequence_evidence_complete")
            ),
            "consequence_uncertainty_reason_codes": list(
                binding.get("consequence_uncertainty_reason_codes") or []
            ),
            "owner_decision_required": bool(
                binding.get("owner_decision_required")
            ),
            "physical_consequence": str(consequence),
            "evidence_fingerprint": str(
                binding.get("evidence_fingerprint")
            ),
            "generation": str(provenance.get("generation", "unknown")),
            "index_fingerprint": str(
                provenance.get("fingerprint", "unknown")
            ),
        },
        {
            "field": "home_assistant_version",
            "trigger": "reviewed_semantics_version_admission",
            "observed_version": str(
                binding.get("home_assistant_version_observed")
            ),
            "observation_status": str(
                binding.get("home_assistant_version_observation_status")
            ),
            "admitted": bool(
                binding.get("home_assistant_version_admitted")
            ),
            "supported_versions": [
                str(item)
                for item in (
                    binding.get("home_assistant_supported_versions") or []
                )
            ],
        },
    ]
    group_hold = binding.get("group_membership_hold")
    if isinstance(group_hold, dict):
        named = [
            str(item.get("group_entity_id"))
            for item in group_hold.get("groups") or []
            if isinstance(item, dict) and item.get("membership") != "possible"
        ]
        unresolved = [
            str(code) for code in group_hold.get("unresolved_reason_codes") or []
        ]
        notes = []
        if named:
            notes.append(
                "This helper is a member of "
                + ", ".join(named)
                + (" and more groups" if group_hold.get("groups_truncated") else "")
                + "; automations that reference a group are not attributed "
                "to its members yet."
            )
        if unresolved:
            notes.append(
                "Group membership of this helper could not be fully resolved ("
                + ", ".join(unresolved)
                + "); it is treated as a possible group member."
            )
        warnings = [
            *warnings,
            " ".join(notes)
            + " Group membership keeps this plan elevated; its consequence "
            "is never reported as none.",
        ]
    return ChangeRiskAssessment(
        level=level,
        reasons=reasons,
        apply_allowed=eligible,
        evidence=risk_evidence,
        warnings=warnings,
    )


__all__ = [
    "GROUP_MEMBERSHIP_UNATTRIBUTED_REASON",
    "GROUP_MEMBERSHIP_UNRESOLVED_REASON",
    "HELPER_DEPENDENCY_RISK_MODEL",
    "INPUT_BOOLEAN_DEPENDENCY_MODEL",
    "HELPER_DEPENDENCY_RISK_COMPATIBLE_MODELS",
    "HELPER_DEPENDENCY_RISK_EXECUTION_MODELS",
    "VERSION_UNAVAILABLE_REASON",
    "VERSION_UNREADABLE_REASON",
    "VERSION_UNSUPPORTED_REASON",
    "home_assistant_version_admission",
    "HelperDependencyRiskService",
    "build_helper_dependency_risk_binding",
    "helper_dependency_risk_assessment",
    "read_runtime_helper_dependency_risk",
]
