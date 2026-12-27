"""Entity dependency analysis orchestration, assessment, and pagination."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import base64
import hashlib
import json
import time
from typing import Any

from ..configuration import load_settings
from ..errors import EngineeringServerError, ErrorCode, GovernanceError, InvalidRequestError
from ..observability import METRICS
from ..paging import ENVELOPE_RESERVE_CHARS
from ..sanitization import sanitize_untrusted_data
from ..untrusted_text import screen_tree
from .bounded_sources import EMPTY as EMPTY_BOUNDED, bounded_source_entries, screening_warnings, target_availability
from .extraction import valid_entity_id
from .global_sources import GLOBAL_SOURCE_TYPES
from .index import (
    DependencyIndex,
    target_membership_findings,
    target_query_entities,
    target_reader_ids,
    target_step_visible,
    target_withheld_yaml,
)
from .models import DependencyFinding, SOURCE_TYPES, SourceCoverageItem, _evidence_digest
from .script_calls import traverse_script_calls, MAX_GRAPH_RESULTS, MAX_GRAPH_STEPS
from .script_sources import _GAPS as SCRIPT_GAPS, STORED_SCRIPT_PROVIDER


@dataclass
class AnalysisOutput:
    data: dict[str, Any]
    warnings: list[str]
    metadata: dict[str, Any]
    partial: bool


# HAMCP-607: the longest body-derived path seen on a real house is 124 bytes.
MAX_EXIT_VALUE_BYTES = 512
# HAMCP-806(b): one warning for the merged script row's dynamic references.
DYNAMIC_SUMMARY_WARNING = (
    "{count} dynamic reference(s) at {locations} location(s), {templates} distinct template(s)"
)
YAML_DYNAMIC_GAP = "script_dynamic_reference_unresolved"


class EntityDependencyAnalysisService:
    def __init__(self, index: DependencyIndex, *, response_limit: int | None = None):
        self.index = index
        self.response_limit = (
            response_limit if response_limit is not None else load_settings().response_size_limit
        )

    def known_secrets(self) -> tuple[str, ...]:
        secret = getattr(self.index.provider, "secret", "")
        return (secret,) if isinstance(secret, str) and secret else ()

    async def analyze(
        self,
        *,
        entity_id: str,
        detail_level: str = "summary",
        include_indirect: bool = False,
        max_depth: int = 2,
        source_types: list[str] | None = None,
        limit: int = 50,
        cursor: str = "",
        refresh_index: bool = False,
    ) -> AnalysisOutput:
        request_started = time.perf_counter()
        METRICS.record_dependency_analysis_request()
        target = entity_id.strip().lower()
        if not valid_entity_id(target):
            METRICS.record_dependency_analysis_failure("request_validation")
            raise InvalidRequestError(details={"operation": "entity_dependency_analysis"})
        if detail_level not in {"summary", "standard", "evidence"}:
            METRICS.record_dependency_analysis_failure("request_validation")
            raise InvalidRequestError(details={"operation": "entity_dependency_analysis"})
        try:
            max_depth = int(max_depth)
            limit = int(limit)
        except (TypeError, ValueError) as exc:
            METRICS.record_dependency_analysis_failure("request_validation")
            raise InvalidRequestError(details={"operation": "entity_dependency_analysis"}) from exc
        if not 1 <= max_depth <= 3 or not 1 <= limit <= 100:
            METRICS.record_dependency_analysis_failure("request_validation")
            raise InvalidRequestError(details={"operation": "entity_dependency_analysis"})
        requested = list(dict.fromkeys(source_types or SOURCE_TYPES))
        if any(item not in SOURCE_TYPES for item in requested):
            METRICS.record_dependency_analysis_failure("request_validation")
            raise InvalidRequestError(details={"operation": "entity_dependency_analysis"})

        def visible_scripts(snapshot):
            return (
                snapshot.script_diagnostics.visible()
                if snapshot is not None and snapshot.script_diagnostics is not None
                and ("script" in requested or "automation" in requested) else None
            )

        def visible_globals(snapshot):
            # HAMCP-227: scene, group, template and dashboard diagnostic partition.
            sources = getattr(snapshot, "global_sources", None) if snapshot is not None else None
            return sources.visible() if sources is not None else None

        def query_identity(diagnostic, global_sources=None, references=None):
            parts = (target, detail_level, include_indirect, max_depth, requested)
            extra = tuple(item.fingerprint for item in (diagnostic, global_sources) if item is not None)
            # HAMCP-619: target membership is outside the snapshot fingerprint.
            if references is not None and references.steps:
                extra += (references.fingerprint,)
            return _query_fingerprint(*parts, *extra) if extra else _query_fingerprint(*parts)

        query_fingerprint = query_identity(
            visible_scripts(self.index.snapshot), visible_globals(self.index.snapshot),
            getattr(self.index.snapshot, "target_references", None),
        )
        offset = 0
        if cursor:
            try:
                if refresh_index:
                    raise GovernanceError(ErrorCode.STALE_CURSOR)
                identity = self.index.active_identity()
                offset = _decode_cursor(
                    cursor,
                    str(identity.get("fingerprint") or ""),
                    query_fingerprint,
                )
                if not identity.get("valid"):
                    raise GovernanceError(ErrorCode.STALE_CURSOR)
            except GovernanceError as exc:
                METRICS.record_dependency_analysis_failure(exc.code.value)
                raise

        try:
            snapshot, rebuilt, lookup_duration_ms = await self.index.get(refresh=refresh_index)
        except EngineeringServerError:
            METRICS.record_dependency_analysis_failure("provider_operational_failure")
            raise
        except Exception as exc:
            METRICS.record_dependency_analysis_failure("internal_error")
            raise GovernanceError(ErrorCode.ANALYSIS_UNAVAILABLE) from exc

        diagnostic = visible_scripts(snapshot)
        global_sources = visible_globals(snapshot)
        references = getattr(snapshot, "target_references", None)
        if cursor and query_fingerprint != query_identity(diagnostic, global_sources, references):
            raise GovernanceError(ErrorCode.STALE_CURSOR)
        query_fingerprint = query_identity(diagnostic, global_sources, references)
        analysis_findings = (
            snapshot.findings
            + (diagnostic.findings if diagnostic else ())
            + partition_findings(global_sources, diagnostic)
        )
        call_findings = diagnostic.call_findings if diagnostic else ()
        # Prefer the invocation classification to a duplicate structured target
        # at the same path; leave the shared snapshot untouched.
        call_keys = {(x.source_type, x.source_id, x.config_path, x.target_entity_id) for x in call_findings}
        analysis_findings = tuple(x for x in analysis_findings
            if (x.source_type, x.source_id, x.config_path, x.target_entity_id) not in call_keys) + call_findings
        analysis_dynamic = snapshot.dynamic_references + (diagnostic.dynamic_references if diagnostic else ())
        analysis_coverage = merged_coverage(snapshot.coverage, diagnostic, global_sources)
        # HAMCP-619 (E4a F): device, area, floor and label membership, resolved
        # for this query only, for the target and its intermediates.
        members = target_membership_findings(
            references,
            target_query_entities(
                analysis_findings, target, include_indirect=include_indirect, max_depth=max_depth,
            ),
            step_visible=target_step_visible(
                target_withheld_yaml(global_sources), target_reader_ids(snapshot),
            ),
        )
        indirect_gaps: list[str] = []
        direct, findings = select_dependency_findings(
            analysis_findings + tuple(members),
            target,
            requested,
            include_indirect=include_indirect,
            max_depth=max_depth,
            gaps=indirect_gaps,
        )

        graph_gaps = list(diagnostic.call_gaps) if diagnostic else []
        if diagnostic and include_indirect:
            indirect, traversal_gaps = traverse_script_calls(
                analysis_findings, call_findings, target=target, requested=requested, max_depth=max_depth,
            )
            graph_gaps.extend(traversal_gaps)
            findings = sorted({x.evidence_id: x for x in (*findings, *indirect)}.values(), key=_sort_key)

        if cursor and snapshot.fingerprint != str(self.index.active_identity().get("fingerprint") or ""):
            raise GovernanceError(ErrorCode.STALE_CURSOR)
        requested_limit = limit
        effective_limit = min(requested_limit, 100)
        window = findings[offset : offset + effective_limit]

        metadata = dict(snapshot.target_metadata.get(target, {}))
        metadata.setdefault("entity_id", target)
        metadata.setdefault("entity_exists", False)
        metadata.setdefault("registry_entry_exists", False)
        metadata.setdefault("domain", target.split(".", 1)[0])
        availability = target_availability(metadata)
        metadata = _safe_target_metadata(metadata)

        coverage = _coverage_for(
            analysis_coverage,
            requested,
            findings,
            cache_hit=not rebuilt,
        )
        partial = any(item.completeness in {"partial", "unavailable", "unsupported"} for item in coverage if item.completeness != "not_requested")
        # Even automation-only indirect results depend on partial script
        # discovery/read coverage; filtering source rows must not erase that gap.
        graph_requested = bool({"automation", "script"}.intersection(requested)) and (
            include_indirect or target.startswith("script.") or "script" in requested or bool(graph_gaps)
        )
        if graph_requested:
            partial = True
        # HAMCP-508 SI-4: count before the warning bound; withheld ones make it partial.
        dynamic_in_scope = [item for item in analysis_dynamic if item.source_type in requested]
        dynamic = dynamic_in_scope[:MAX_DYNAMIC_WARNINGS]
        dynamic_withheld = len(dynamic_in_scope) - len(dynamic)
        # HAMCP-508 SI-3: a capped group/template walk is not the full indirect set.
        if dynamic_withheld or indirect_gaps:
            partial = True
        warnings = [warning for item in coverage for warning in item.warnings]
        if graph_requested:
            warnings.extend(diagnostic.coverage.warnings if diagnostic else [
                "Script call evidence is unavailable; indirect script dependencies cannot be excluded."
            ])
            warnings.extend(graph_gaps)
        warnings.extend(item.warning + f" Source: {item.source_type}/{item.source_id}, path {_exit_text(item.config_path, self.known_secrets())}." for item in dynamic)
        if dynamic_withheld:
            warnings.append(
                f"{DYNAMIC_WARNING_LIMIT_ID}: {dynamic_withheld} of {len(dynamic_in_scope)} unresolved dynamic "
                f"reference(s) are not listed beyond the bounded {MAX_DYNAMIC_WARNINGS}."
            )
        warnings.extend(
            f"{gap}: indirect group/template dependencies stopped at the bounded {MAX_INDIRECT_RESULTS}; "
            "more may exist." for gap in indirect_gaps
        )
        # HAMCP-226: every requested-scope source that hit a bound is named,
        # whatever the target: any of them could reference it (HAAC-E002a).
        bounded = bounded_source_entries(
            (
                *snapshot.obligations,
                *(diagnostic.bounded_obligations if diagnostic else ()),
                *(global_sources.bounded_obligations if global_sources else ()),
            ),
            known_secrets=self.known_secrets(),
            source_types=requested,
        )
        if bounded.total:
            partial = True
        # Ahead of the per-coverage warnings, so the 20-warning bound cannot drop them.
        warnings[:0] = screening_warnings(bounded)
        if availability["state"] in {"unavailable", "unknown"}:
            warnings.append(f"The target entity exists but its current state is {availability['state']}.")
        possible_stale = not metadata["entity_exists"] and bool(direct)

        assessment_status, reason = _assessment(bool(direct), any(not item.direct for item in findings), partial, possible_stale)
        def render(count: int):
            """The reply for the first ``count`` rows of this window."""
            page = window[:count]
            next_offset = offset + len(page)
            has_more = next_offset < len(findings)
            next_cursor = _encode_cursor(snapshot.fingerprint, query_fingerprint, next_offset) if has_more else None
            page_warnings = list(warnings)
            if has_more:
                page_warnings.append("Findings were truncated; continue with the returned cursor.")
            if possible_stale:
                page_warnings.append("The target entity is missing but configuration references remain; this may be stale configuration.")
            path_ids = {edge for item in page if not item.direct and item.relation == "script_call"
                        for edge in item.evidence_path}
            path_evidence = [
                {"evidence_id": item.evidence_id, "source_type": item.source_type,
                 "source_id": item.source_id, "source_entity_id": item.source_entity_id,
                 "target_entity_id": item.target_entity_id, "relation": item.relation,
                 "config_path": _exit_text(item.config_path, self.known_secrets()),
                 # HAMCP-212: a script's evidence names the source it was read from.
                 "provider": (
                     (diagnostic.provider_for(item.source_id) if diagnostic else STORED_SCRIPT_PROVIDER)
                     if item.source_type == "script"
                     # HAMCP-227: scene, group and dashboard evidence names its own source.
                     else global_sources.provider_for(item.source_type)
                     if global_sources and item.source_type in GLOBAL_SOURCE_TYPES
                     else "direct_ha_api"
                 )}
                for item in analysis_findings if item.evidence_id in path_ids
            ]
            data = {
                "target": metadata,
                "target_availability": availability,
                "overview": {
                    "dependency_status": "referenced" if findings else "not_detected",
                    "direct_reference_count": len(direct),
                    "indirect_reference_count": sum(not item.direct for item in findings),
                    "unique_source_count": len({(item.source_type, item.source_id) for item in findings}),
                    "unresolved_dynamic_reference_count": len(dynamic_in_scope),
                    "unresolved_dynamic_reference_withheld": dynamic_withheld,
                    "indirect_reference_gaps": list(indirect_gaps),
                    "coverage_complete": not partial,
                    "possible_stale_reference": possible_stale,
                },
                "count_notes": {
                    "direct_reference_count": (
                        "Findings that name the target themselves; indirect_reference_count "
                        "counts the ones reached through another object."),
                    "indirect_reference_count": (
                        "Findings reached through another object; direct_reference_count "
                        "counts the ones that name the target."),
                    "unique_source_count": (
                        "Distinct automations, scripts and other sources behind the findings, "
                        "counting direct_reference_count and indirect_reference_count together."),
                    "unresolved_dynamic_reference_count": (
                        "References whose target is built at run time and could not be resolved; "
                        "not part of direct_reference_count."),
                },
                "assessment": {"rename_or_removal_status": assessment_status, "reason": reason},
                "findings": [
                    _summary_finding(item, self.known_secrets())
                    if detail_level == "summary"
                    else _public_finding(item, self.known_secrets(), include_excerpt=detail_level == "evidence")
                    for item in page
                ],
                "source_coverage": [item.public() for item in coverage],
                **bounded.public(),
                "pagination": {
                    "requested_limit": requested_limit,
                    "effective_limit": effective_limit,
                    "maximum_limit": 100,
                    # HAMCP-707: a page the reply budget cut says so; that
                    # reason outranks the maximum_limit clamp.
                    "clamped": len(page) < len(window) or effective_limit != requested_limit,
                    "clamp_reason": (
                        "response_size_limit" if len(page) < len(window)
                        else "maximum_limit" if effective_limit != requested_limit else None),
                    "returned": len(page),
                    "total": len(findings),
                    "total_complete": not indirect_gaps,
                    "has_more": has_more,
                    "next_cursor": next_cursor,
                },
                "script_call_graph": {
                    "considered": bool(diagnostic),
                    "completeness": ("unavailable" if diagnostic is None or diagnostic.coverage.completeness == "unavailable"
                                     else "partial"),
                    "max_depth": max_depth,
                    "maximum_indirect_results": MAX_GRAPH_RESULTS,
                    "maximum_traversal_steps": MAX_GRAPH_STEPS,
                    "gaps": graph_gaps,
                    "path_evidence": sorted(path_evidence, key=lambda item: item["evidence_id"]),
                    "configuration_providers": list(dict.fromkeys(
                        [provider for provider in ("direct_ha_api", *diagnostic.coverage.provider.split("+")) if provider != "none"]
                    )) if diagnostic else [],
                    "script_provider_policy": diagnostic.coverage.policy if diagnostic else None,
                    "limitations": diagnostic.coverage.warnings[:10] if diagnostic else [],
                    "fallback_occurred": False,
                },
                "index": {
                    "fingerprint": index_fingerprint(snapshot, diagnostic, global_sources)[:16],
                    "generation": snapshot.generation,
                    "built_at": snapshot.built_at,
                    "cache_hit": not rebuilt,
                    "refreshed": bool(refresh_index and rebuilt),
                    "lookup_duration_ms": round(lookup_duration_ms, 3),
                    "original_build_duration_ms": round(snapshot.build_duration_ms, 3),
                    "current_request_duration_ms": round(
                        (time.perf_counter() - request_started) * 1000,
                        3,
                    ),
                    **self.index.evidence_metadata(snapshot),
                },
            }
            # HAMCP-226: Home Assistant's names, IDs, paths and excerpts leave
            # through the default-mode screen. A withheld field keeps its finding,
            # so a reference is never hidden by withholding its name.
            data, screened = screen_tree(data, self.known_secrets())
            page_warnings, screened_warnings = screen_tree(list(dict.fromkeys(page_warnings)), self.known_secrets())
            page_warnings[:0] = screening_warnings(EMPTY_BOUNDED, screened + screened_warnings)
            return data, list(dict.fromkeys(page_warnings))[:20], has_more

        # HAMCP-666: fit the page to the response budget before a cursor exists,
        # so the cursor advances by the rows the reply carries and no more.
        reply_metadata = {"detail_level": detail_level, "partial": partial}
        rendered: dict[int, tuple[dict[str, Any], list[str], bool]] = {}

        def reply_size(count: int) -> int:
            rendered[count] = render(count)
            data, page_warnings, _more = rendered[count]
            return _compact_size({"data": data, "warnings": page_warnings, "metadata": reply_metadata})

        count = _largest_fitting(len(window), reply_size, self.response_limit - ENVELOPE_RESERVE_CHARS)
        if window and count == 0:
            METRICS.record_dependency_analysis_failure(ErrorCode.ANALYSIS_UNAVAILABLE.value)
            raise GovernanceError(
                ErrorCode.ANALYSIS_UNAVAILABLE,
                details={
                    "field": "response_limit",
                    "reason": "complete_page_exceeds_response_budget",
                    "operation": "entity_dependency_analysis",
                },
            )
        data, warnings, has_more = rendered.get(count) or render(count)
        if has_more:
            METRICS.record_dependency_truncation()
        METRICS.record_dependency_analysis_success()
        if partial:
            METRICS.record_dependency_analysis_partial()
        return AnalysisOutput(data, warnings, reply_metadata, partial)


def _compact_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str))


def _largest_fitting(count: int, size_of, budget: int) -> int:
    """The most rows (up to ``count``) whose reply is no larger than ``budget``.

    ``size_of`` grows with the row count except that the full window may drop
    its cursor, so the full window is tried first and the rest is bisected.
    """
    if size_of(count) <= budget:
        return count
    fits, fails = 0, count
    while fails - fits > 1:
        middle = (fits + fails) // 2
        if size_of(middle) <= budget:
            fits = middle
        else:
            fails = middle
    return fits


def merged_coverage(coverage, scripts=None, global_sources=None) -> tuple[SourceCoverageItem, ...]:
    """Snapshot rows with the diagnostic partitions' rows in their place.

    The governance-bound snapshot keeps its own rows (and fingerprint); only
    analysis output shows the diagnostic partitions' real completeness.
    """
    output = []
    yaml_scripts = yaml_script_row(scripts, global_sources)
    for item in coverage:
        if scripts is not None and item.source_type == "script":
            output.append(_with_yaml_scripts(scripts.coverage, yaml_scripts))
        elif yaml_scripts is not None and item.source_type == "script":
            # HAMCP-264: no loaded-script diagnostic; the YAML script row stands in.
            output.append(yaml_scripts)
        elif global_sources is not None and item.source_type in GLOBAL_SOURCE_TYPES:
            output.append(global_sources.coverage_for(item.source_type) or item)
        else:
            output.append(item)
    return tuple(output)


def partition_findings(global_sources, scripts=None) -> tuple[DependencyFinding, ...]:
    """The partition findings, without YAML scripts the script diagnostic analysed.

    HAMCP-264: a script whose loaded or stored configuration the diagnostic
    read is authoritative there; only YAML-only scripts are added.
    """
    if global_sources is None:
        return ()
    analysed = {key for key, _ in scripts.source_providers} if scripts is not None else set()
    seen = {item.evidence_id for item in scripts.findings} if scripts is not None else set()
    return tuple(
        item for item in global_sources.findings
        if item.source_type != "script"
        or (item.source_id not in analysed and item.evidence_id not in seen)
    )


def yaml_script_row(scripts, global_sources) -> SourceCoverageItem | None:
    """HAMCP-806(b): the YAML script row with each dynamic location counted once.

    A script the diagnostic analysed has its dynamic references there as
    evidence, so the YAML reader's count for it is not a second gap. One
    warning gives the references, the distinct configuration paths holding
    them and an upper bound on the distinct templates: a loaded location with no matching YAML digests
    counts as a template of its own. A withheld or unread YAML row lends no
    provider, count or summary, only its single unavailable line.
    """
    yaml_row = global_sources.coverage_for("script") if global_sources is not None else None
    if yaml_row is None or yaml_row.provider == "none":
        return yaml_row
    if yaml_row.completeness == "unavailable":
        return replace(yaml_row, provider="none", failed_item_count=0, warnings=yaml_row.warnings[:1])
    analysed = {key for key, _ in scripts.source_providers} if scripts is not None else set()
    yaml = {key: (count, digests) for key, count, digests, _ in global_sources.script_dynamic}
    excluded = sum(count for key, (count, _) in yaml.items() if key in analysed)
    yaml_only = sum(count for key, (count, _) in yaml.items() if key not in analysed)
    yaml_only_locations = sum(
        paths for key, _, _, paths in global_sources.script_dynamic if key not in analysed)
    templates = {digest for key, (_, digests) in yaml.items() if key not in analysed for digest in digests}
    loaded = scripts.dynamic_references if scripts is not None else ()
    unmatched = 0
    for key, count in Counter(item.source_id for item in loaded).items():
        yaml_count, digests = yaml.get(key, (None, ()))
        if yaml_count == count:
            templates.update(digests)
        else:
            unmatched += count
    total = len(loaded) + yaml_only
    locations = len({(item.source_id, item.config_path) for item in loaded}) + yaml_only_locations
    warnings = [DYNAMIC_SUMMARY_WARNING.format(
        count=total, locations=locations, templates=len(templates) + unmatched)] if total else []
    for line in yaml_row.warnings:
        if not line.startswith(f"{YAML_DYNAMIC_GAP}: "):
            warnings.append(line)
        elif (remaining := int(line.split(": ", 1)[1]) - excluded) > 0:
            warnings.append(f"{YAML_DYNAMIC_GAP}: {remaining}")
    return replace(yaml_row, failed_item_count=max(0, yaml_row.failed_item_count - excluded), warnings=warnings)


def _with_yaml_scripts(row: SourceCoverageItem, yaml_row: SourceCoverageItem | None) -> SourceCoverageItem:
    """The script diagnostic row with the YAML script row's evidence and limits."""
    if yaml_row is None:
        return row
    if yaml_row.provider == "none":
        return replace(row, warnings=[*row.warnings, *yaml_row.warnings[:1]])
    providers = [name for name in (*row.provider.split("+"), yaml_row.provider) if name != "none"]
    return replace(
        row,
        provider="+".join(dict.fromkeys(providers)),
        # The diagnostic is partial by design and YAML is at most partial.
        completeness="partial",
        failed_item_count=row.failed_item_count + yaml_row.failed_item_count,
        # After the diagnostic's fixed gaps, so the public 10-warning bound keeps them.
        warnings=[*row.warnings[:len(SCRIPT_GAPS)], *yaml_row.warnings, *row.warnings[len(SCRIPT_GAPS):]],
        policy=f"{row.policy}; YAML scripts: {yaml_row.policy}",
    )


def index_fingerprint(snapshot, scripts=None, global_sources=None) -> str:
    """The snapshot fingerprint, extended by any diagnostic partition shown."""
    extra = tuple(item.fingerprint for item in (scripts, global_sources) if item is not None)
    return _query_fingerprint(snapshot.fingerprint, *extra) if extra else snapshot.fingerprint


def source_selected(item: DependencyFinding, requested: list[str]) -> bool:
    if item.source_type == "script":
        return "script" in requested
    if item.relation.startswith("blueprint"):
        return "blueprint" in requested or "automation" in requested
    return item.source_type in requested


MAX_INDIRECT_RESULTS = 500
INDIRECT_LIMIT_GAP = "indirect_dependency_limit_exceeded"
MAX_DYNAMIC_WARNINGS = 10
DYNAMIC_WARNING_LIMIT_ID = "unresolved_dynamic_reference_limit_exceeded"


def traverse_indirect_dependencies(
    all_findings, target: str, requested: list[str], max_depth: int, gaps: list[str] | None = None
) -> list[DependencyFinding]:
    results = []
    frontier = [(target, 0, tuple())]
    visited = {target}
    while frontier and len(results) < MAX_INDIRECT_RESULTS:
        current, depth, path = frontier.pop(0)
        if depth >= max_depth:
            continue
        memberships = [
            item for item in all_findings
            if item.target_entity_id == current and item.source_type in {"group", "template"} and item.source_entity_id
        ]
        for membership in sorted(memberships, key=_sort_key):
            intermediate = membership.source_entity_id.lower()
            if intermediate in visited:
                continue
            visited.add(intermediate)
            inbound = [
                item
                for item in all_findings
                if item.target_entity_id == intermediate
                and source_selected(item, requested)
            ]
            for item in inbound:
                chain = (*path, membership.evidence_id, item.evidence_id)
                results.append(
                    replace(
                        item,
                        evidence_id="ind_" + hashlib.sha256("|".join(chain).encode()).hexdigest()[:24],
                        direct=False,
                        depth=depth + 2,
                        confidence="exact_static_chain",
                        evidence_path=chain,
                        evidence_summary=f"Static dependency through {intermediate}.",
                    )
                )
            frontier.append((intermediate, depth + 1, (*path, membership.evidence_id)))
    if len(results) >= MAX_INDIRECT_RESULTS:
        METRICS.record_dependency_truncation()
    # HAMCP-508 SI-3: more results than kept, or a walk left unfinished.
    if gaps is not None and (len(results) > MAX_INDIRECT_RESULTS or (len(results) >= MAX_INDIRECT_RESULTS and frontier)):
        gaps.append(INDIRECT_LIMIT_GAP)
    return results[:MAX_INDIRECT_RESULTS]


def select_dependency_findings(
    all_findings,
    target: str,
    requested: list[str],
    *,
    include_indirect: bool,
    max_depth: int,
    gaps: list[str] | None = None,
) -> tuple[list[DependencyFinding], list[DependencyFinding]]:
    """Select direct and explicit indirect findings from one shared index.

    Both dependency analysis and change-impact analysis use this function so
    the latter cannot drift into a second dependency graph implementation.
    """

    direct = [
        item
        for item in all_findings
        if item.target_entity_id == target and source_selected(item, requested)
    ]
    findings = list(direct)
    if include_indirect:
        findings.extend(
            traverse_indirect_dependencies(
                all_findings, target, requested, max_depth, gaps
            )
        )
    return direct, sorted(
        {item.evidence_id: item for item in findings}.values(), key=_sort_key
    )


def _coverage_for(items, requested, findings, *, cache_hit: bool):
    output = []
    for item in items:
        copy = replace(item)
        copy.index_build_duration_ms = item.duration_ms
        copy.cached_provenance = cache_hit
        if cache_hit:
            copy.duration_ms = 0.0
        if item.source_type in SOURCE_TYPES and item.source_type not in requested:
            copy.completeness = "not_requested"
            copy.evidence_count = 0
            copy.failed_item_count = 0
            copy.warnings = []
        else:
            copy.evidence_count = sum(
                (finding.source_type == item.source_type)
                or (item.source_type == "blueprint" and finding.source_type != "script"
                    and finding.relation.startswith("blueprint"))
                for finding in findings
            )
        output.append(copy)
    return output


def _sort_key(item: DependencyFinding):
    relation_priority = {
        "trigger": 0, "condition": 1, "choose_condition": 1, "if_condition": 1,
        "repeat_condition": 1, "wait_for_trigger": 1, "service_target": 2,
        "action_target": 2, "action_data": 3, "template_literal": 4,
    }
    return (
        not item.direct,
        item.match_type not in {"structured_exact", "blueprint_resolved"},
        relation_priority.get(item.relation, 5),
        item.source_type,
        item.source_name or "",
        item.config_path,
        item.evidence_id,
    )


def _assessment(direct: bool, indirect: bool, partial: bool, stale: bool):
    if direct:
        return "not_safe", "Direct references were found." + (" The missing entity may have stale references." if stale else "")
    if indirect:
        return "references_found", "Explicit indirect references were found."
    if partial:
        return "unknown_due_to_incomplete_coverage", "No references were detected, but source coverage is incomplete."
    return "no_references_detected_within_coverage", "No references were detected within configured complete coverage."


def _safe_target_metadata(value):
    allowed = {"entity_id", "entity_exists", "registry_entry_exists", "domain", "platform", "device_id", "area_id", "disabled", "hidden", "friendly_name", "state"}
    return {key: value.get(key) for key in allowed if key in value}


def _exit_text(value: str, known_secrets: tuple[str, ...] = ()) -> str:
    """HAMCP-592 Q-M, HAMCP-607: a body-derived path or key leaves through the strict sanitizer.

    A configuration path and a blueprint input name are built from the keys of
    the configuration body, stored or loaded, which no earlier step sanitizes.
    A value the strict sanitizer would change, one that contains a configured
    known secret, or one over ``MAX_EXIT_VALUE_BYTES`` is replaced whole by its
    digest, as obligation evidence is (``models._bounded_evidence_text``).
    """
    original = value if isinstance(value, str) else str(value)
    if len(original.encode("utf-8", errors="replace")) > MAX_EXIT_VALUE_BYTES:
        return _evidence_digest(original)
    safe = sanitize_untrusted_data(original, known_secrets=known_secrets).value
    if not isinstance(safe, str) or safe != original:
        return _evidence_digest(original)
    return safe


def _public_finding(
    item: DependencyFinding, known_secrets: tuple[str, ...] = (), *, include_excerpt: bool
) -> dict[str, Any]:
    value = item.public(include_excerpt=include_excerpt)
    value["config_path"] = _exit_text(item.config_path, known_secrets)
    if "blueprint_input" in value:
        value["blueprint_input"] = _exit_text(item.blueprint_input, known_secrets)
    return value


def _summary_finding(item: DependencyFinding, known_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    value = {
        "evidence_id": item.evidence_id,
        "source_type": item.source_type,
        "source_id": item.source_id,
        "source_name": item.source_name,
        "relation": item.relation,
        "direct": item.direct,
        "depth": item.depth,
        "configuration_path": _exit_text(item.config_path, known_secrets),
    }
    if not item.direct:
        value["evidence_path"] = list(item.evidence_path)
    return value


def _query_fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _encode_cursor(index_fingerprint: str, query_fingerprint: str, offset: int) -> str:
    raw = json.dumps({"f": index_fingerprint, "q": query_fingerprint, "o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str, index_fingerprint: str, query_fingerprint: str) -> int:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode())
        offset = int(value["o"])
        if offset < 0 or value.get("q") != query_fingerprint:
            raise ValueError
    except Exception as exc:
        raise GovernanceError(ErrorCode.INVALID_CURSOR) from exc
    if value.get("f") != index_fingerprint:
        raise GovernanceError(ErrorCode.STALE_CURSOR)
    return offset
