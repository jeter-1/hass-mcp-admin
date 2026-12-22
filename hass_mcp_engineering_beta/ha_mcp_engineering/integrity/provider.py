"""Read-only evidence provider for global configuration-integrity analysis."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import asdict, replace
import hashlib
import json
import time
from typing import Any

from ..clients.paths import rest_path
from ..cooperative import yield_to_due_work
from ..dependency.bounded_sources import bounded_source_entries
from ..dependency.global_sources import GlobalBoundedTerminal
from ..dependency.index import (
    target_dashboard_documents,
    target_reader_ids,
    target_reference_summary,
    target_summary_warnings,
    target_withheld_yaml,
)
from ..dependency.models import SOURCE_TYPES
from ..dependency.script_sources import _GAPS as SCRIPT_GAPS
from ..dependency.service import partition_findings, yaml_script_row
from ..providers import (
    EngineeringEvidenceProvider,
    EvidenceRequest,
    ProviderCapability,
    ProviderCompleteness,
    ProviderCoverage,
    ProviderError,
    ProviderFailureCategory,
    ProviderResult,
)
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from ..untrusted_text import screen_fields
from .models import IntegrityEvidenceBundle, IntegritySourceCoverage


MAX_INDEX_REFERENCES = 10_000
MAX_DYNAMIC_REFERENCES = 1_000
# HAMCP-267: scene, group and dashboard references from the diagnostic
# partition (``snapshot.global_sources``), bounded apart from the snapshot cap.
# HAMCP-482: YAML template references share that partition and its cap.
MAX_PARTITION_REFERENCES = 10_000
PARTITION_SOURCE_TYPES = ("scene", "group", "template", "dashboard")
# HAMCP-482: script references (loaded, stored and YAML-only scripts, and the
# calls a script makes) and script dynamic references have their own budgets,
# so script volume never displaces automation evidence, nor the reverse.
MAX_SCRIPT_REFERENCES = 10_000
MAX_SCRIPT_DYNAMIC_REFERENCES = 1_000
SCRIPT_REFERENCE_LIMIT = "integrity_script_reference_limit"
SCRIPT_DYNAMIC_REFERENCE_LIMIT = "integrity_script_dynamic_reference_limit"
NO_SCRIPT_DIAGNOSTIC_WARNING = (
    "No admitted script reader; loaded and stored scripts were not read."
)


# HAMCP-579: the sources whose service-name calls are extracted, and the
# bounds on the Core service list read to check them.
SERVICE_CHECK_SOURCE_TYPES = ("automation", "script", "template")
# HAMCP-580 R1-01: template service coverage is checked only when every template
# entity's script fields were walked; each of these gaps names one that was not.
# HAMCP-806(c): what the script row's ``items_examined`` counts.
SCRIPT_EXAMINED_WARNING = (
    "items_examined counts references (exact {exact}, dynamic {dynamic}) "
    "from {documents} script document(s)"
)
TEMPLATE_UNWALKED_GAPS = (
    "service_reference_template_platform_unknown",
    "service_reference_template_blueprint_not_walked",
)
MAX_SERVICE_LIST_DOMAINS = 2_000
MAX_SERVICE_NAMES = 10_000
MISSING_SERVICE_TYPE = "missing_service_reference"


# HAMCP-226: the screened fields of each index reference (``untrusted_text``).
REFERENCE_IDENTIFIER_KEYS = (
    "target_entity_id",
    "service",
    "source_id",
    "source_entity_id",
    "config_path",
    "blueprint_path",
    "blueprint_input",
    "possible_entity_ids",
    "literal_label_selectors",
)
REFERENCE_TEXT_KEYS = ("source_name", "excerpt", "evidence_summary", "warning")
# HAMCP-226 review 1 (H1): the screened fields of each state and registry row.
STATE_TEXT_KEYS = ("state", "last_changed")
REGISTRY_TEXT_KEYS = ("platform", "disabled_by")
# HAMCP-805 (E3): the inventories are screened and sanitized this many rows at
# a time, and the admit loop hops after this many records, so a house-size
# read never holds the event loop in one block.
INVENTORY_SLICE_ROWS = 250
ADMIT_SLICE_RECORDS = 64


class DirectHaIntegrityProvider(EngineeringEvidenceProvider):
    """Compose the shared index with one state and one registry inventory."""

    provider_id = "engineering"
    capabilities = frozenset(
        {ProviderCapability.CONFIGURATION_INTEGRITY_ANALYSIS}
    )

    def __init__(
        self,
        index,
        rest_client,
        websocket_client,
        *,
        secret: str = "",
        ha_token: str = "",
        timeout: float = 60.0,
    ):
        self.index = index
        self.rest_client = rest_client
        self.websocket_client = websocket_client
        self.secret = secret
        self.ha_token = ha_token
        self.timeout = max(1.0, min(float(timeout), 120.0))

    @property
    def available(self) -> bool:
        return True

    def active_index_identity(self) -> dict[str, object]:
        """Return only the committed identity; never build during continuation."""

        return self.index.active_identity()

    def active_diagnostic_identity(self) -> str:
        """The committed diagnostic partition as visible now (authority rechecked)."""

        return _diagnostic_identity(self.index)

    async def fetch(self, request: EvidenceRequest) -> ProviderResult:
        started = time.perf_counter()
        try:
            bundle = await asyncio.wait_for(
                self.collect(request.query), timeout=self.timeout
            )
        except (asyncio.TimeoutError, TimeoutError):
            return ProviderResult(
                provider_id=self.provider_id,
                capability=request.capability,
                completeness=ProviderCompleteness.FAILED,
                failure=ProviderError(
                    ProviderFailureCategory.TIMEOUT,
                    "Configuration-integrity evidence collection timed out.",
                    True,
                ),
                coverage=ProviderCoverage(1, 0, ("integrity_evidence",)),
                timing_ms=(time.perf_counter() - started) * 1000,
            )
        except Exception:
            return ProviderResult(
                provider_id=self.provider_id,
                capability=request.capability,
                completeness=ProviderCompleteness.FAILED,
                failure=ProviderError(
                    ProviderFailureCategory.UPSTREAM_ERROR,
                    "Configuration-integrity evidence collection failed.",
                    True,
                ),
                coverage=ProviderCoverage(1, 0, ("integrity_evidence",)),
                timing_ms=(time.perf_counter() - started) * 1000,
            )

        required = [item for item in bundle.coverage if item.required_for_assessment]
        missing = tuple(
            item.source_type for item in required if not item.assessment_complete
        )
        completeness = (
            ProviderCompleteness.COMPLETE
            if not missing
            else ProviderCompleteness.PARTIAL
        )
        return ProviderResult(
            provider_id=self.provider_id,
            capability=request.capability,
            completeness=completeness,
            warnings=[
                warning for item in bundle.coverage for warning in item.warnings
            ][:20],
            timing_ms=(time.perf_counter() - started) * 1000,
            coverage=ProviderCoverage(
                len(required), len(required) - len(missing), missing
            ),
            metadata={
                "source_count": len(bundle.coverage),
                "direct_fallback": False,
                "index_cache_hit": bool(bundle.index.get("cache_hit")),
                "index_generation": int(bundle.index.get("generation", 0)),
            },
            data=bundle,
        )

    async def collect(self, query: dict[str, Any]) -> IntegrityEvidenceBundle:
        started = time.perf_counter()
        requested = list(query["source_types"])
        snapshot, rebuilt, lookup_ms = await self.index.get(
            refresh=bool(query.get("refresh_index"))
        )

        inventories_started = time.perf_counter()
        states_result, registry_result = await asyncio.gather(
            self._current_states(),
            self._entity_registry(),
            return_exceptions=True,
        )
        inventories_duration_ms = (
            time.perf_counter() - inventories_started
        ) * 1000
        states_available = not isinstance(states_result, Exception)
        registry_available = not isinstance(registry_result, Exception)
        current_states, states_withheld, states_text = (
            states_result if states_available else ({}, 0, 0)
        )
        entity_registry, registry_withheld, registry_text = (
            registry_result if registry_available else ({}, 0, 0)
        )

        exact_references = []
        dynamic_references = []
        sanitation_failures: Counter = Counter()
        outside_dynamic_count = 0
        # HAMCP-191 D4: read the snapshot's identity record so bounded
        # extraction text survives this re-scan.
        markers = ReferenceMarkerRegistry(
            inherits=getattr(snapshot, "sanitizer_registry", None)
        )
        known_secrets = (self.secret, self.ha_token)
        screened_text_count = states_text + registry_text
        admitted_since_hop = 0

        async def admit(record, source_type, output):
            """Screen and sanitize one record into ``output`` (HAMCP-226).

            HAMCP-805 (E3): a slice ends with the cooperative hop after
            ``ADMIT_SLICE_RECORDS`` records."""

            nonlocal screened_text_count, admitted_since_hop
            if admitted_since_hop >= ADMIT_SLICE_RECORDS:
                await yield_to_due_work()
                admitted_since_hop = 0
            admitted_since_hop += 1
            screened, withheld_ids, withheld_text = screen_fields(
                record,
                identifier_keys=REFERENCE_IDENTIFIER_KEYS,
                text_keys=REFERENCE_TEXT_KEYS,
                known_secrets=known_secrets,
            )
            if withheld_ids:
                # A withheld identity cannot be named or grouped; the source
                # is reported as a coverage failure instead (HAMCP-226).
                sanitation_failures[source_type] += 1
                return
            screened_text_count += len(withheld_text)
            safe = sanitize_untrusted_data(
                screened,
                known_secrets=known_secrets,
                max_string=500,
                registry=markers,
            )
            if safe.failed_closed or not isinstance(safe.value, dict):
                sanitation_failures[source_type] += 1
                return
            output.append(safe.value)

        # HAMCP-267 and HAMCP-482: read each diagnostic partition once; its
        # findings, rows, calls, terminals and identity all come from this one
        # visible view (authority rechecked). A withdrawn script view carries
        # no findings, dynamics, calls or obligations.
        global_sources = getattr(snapshot, "global_sources", None)
        visible_globals = (
            global_sources.visible() if global_sources is not None else None
        )
        script_diagnostics = getattr(snapshot, "script_diagnostics", None)
        visible_scripts = (
            script_diagnostics.visible() if script_diagnostics is not None else None
        )
        call_findings = (
            visible_scripts.call_findings if visible_scripts is not None else ()
        )
        # HAMCP-482: a call finding replaces any copy at the same path
        # (``entity_dependency_analysis`` precedence).
        call_keys = {_finding_key(item) for item in call_findings}

        replaced = {}
        sources = {}
        for finding in snapshot.findings[:MAX_INDEX_REFERENCES]:
            source_type = _effective_source_type(asdict(finding))
            sources.setdefault((finding.source_type, finding.source_id), finding)
            if _finding_key(finding) in call_keys:
                replaced[_finding_key(finding)] = finding
                continue
            if source_type in requested:
                await admit(asdict(finding), source_type, exact_references)
        # HAMCP-482: an automation's call to a script is an automation
        # reference to a script entity; it never uses the script budget. It
        # carries its caller's source name and state, so an enabled
        # automation's severity does not change: from the replaced copy at its
        # path, else another finding of the same source in this index, else
        # the caller's current state (Cursor r1 HAMCP482-R1-01).
        for finding in sorted(
            (item for item in call_findings if item.source_type != "script"),
            key=lambda item: item.evidence_id,
        ):
            record = asdict(finding)
            source_type = _effective_source_type(record)
            if source_type not in requested:
                continue
            original = replaced.get(_finding_key(finding)) or sources.get(
                (finding.source_type, finding.source_id)
            )
            if original is not None:
                record["source_name"] = original.source_name
                record["source_state"] = original.source_state
            else:
                record["source_state"] = (
                    current_states.get(finding.source_entity_id or "") or {}
                ).get("state")
            await admit(record, source_type, exact_references)

        for item in snapshot.dynamic_references[:MAX_DYNAMIC_REFERENCES]:
            if item.source_type not in requested:
                outside_dynamic_count += 1
                continue
            await admit(asdict(item), item.source_type, dynamic_references)

        script_dropped: Counter = Counter()
        script_terminals = []
        yaml_scripts = tuple(
            item
            for item in partition_findings(visible_globals, visible_scripts)
            if item.source_type == "script"
        )
        if visible_scripts is not None or visible_globals is not None:
            # HAMCP-482: the script family is the script's own calls first,
            # then its other findings and the YAML-only scripts; precedence
            # and deduplication come before the script budget.
            ordered = (
                *sorted(
                    (item for item in call_findings if item.source_type == "script"),
                    key=lambda item: item.evidence_id,
                ),
                *sorted(
                    (
                        item
                        for item in (
                            *(visible_scripts.findings if visible_scripts is not None else ()),
                            *yaml_scripts,
                        )
                        if _finding_key(item) not in call_keys
                    ),
                    key=lambda item: item.evidence_id,
                ),
            )
            seen: set[str] = set()
            family = []
            for item in ordered:
                if item.evidence_id not in seen:
                    seen.add(item.evidence_id)
                    family.append(item)
            if "script" in requested:
                for finding in family[MAX_SCRIPT_REFERENCES:]:
                    script_dropped[SCRIPT_REFERENCE_LIMIT] += 1
                    script_terminals.append(_script_terminal(finding, SCRIPT_REFERENCE_LIMIT))
                for finding in family[:MAX_SCRIPT_REFERENCES]:
                    record = asdict(finding)
                    # A script entity's on/off is not consumer enablement, so
                    # it must not raise a finding's severity.
                    record["source_state"] = None
                    await admit(record, "script", exact_references)
        script_dynamics = (
            visible_scripts.dynamic_references if visible_scripts is not None else ()
        )
        if "script" not in requested:
            outside_dynamic_count += len(script_dynamics)
        else:
            for item in script_dynamics[MAX_SCRIPT_DYNAMIC_REFERENCES:]:
                script_dropped[SCRIPT_DYNAMIC_REFERENCE_LIMIT] += 1
                script_terminals.append(_script_terminal(item, SCRIPT_DYNAMIC_REFERENCE_LIMIT))
            for item in script_dynamics[:MAX_SCRIPT_DYNAMIC_REFERENCES]:
                record = asdict(item)
                record["source_state"] = None
                await admit(record, "script", dynamic_references)

        partition_dropped: Counter = Counter()
        if visible_globals is not None:
            candidates = sorted(
                (
                    item
                    for item in visible_globals.findings
                    if item.source_type in requested
                    and item.source_type in PARTITION_SOURCE_TYPES
                ),
                key=lambda item: item.evidence_id,
            )
            partition_dropped.update(
                item.source_type
                for item in candidates[MAX_PARTITION_REFERENCES:]
            )
            for finding in candidates[:MAX_PARTITION_REFERENCES]:
                record = asdict(finding)
                # A group's "on" or a scene's timestamp is not consumer
                # enablement, so it must not raise a finding's severity.
                record["source_state"] = None
                await admit(record, finding.source_type, exact_references)

        script_row = _script_coverage(
            visible_scripts, visible_globals, yaml_scripts, script_dropped
        )

        service_references, service_names, service_check = (
            await self._service_name_check(
                snapshot, requested, query, current_states, admit,
                visible_scripts, visible_globals,
            )
        )

        coverage = [
            _inventory_coverage(
                "current_states",
                ProviderCapability.CURRENT_ENTITY_STATE.value,
                available=states_available,
                examined=len(current_states),
                withheld=states_withheld,
                failure="The complete current-state inventory could not be read.",
                duration_ms=inventories_duration_ms,
            ),
            _inventory_coverage(
                "entity_registry",
                ProviderCapability.ENTITY_REGISTRY_READ.value,
                available=registry_available,
                examined=len(entity_registry),
                withheld=registry_withheld,
                failure="The complete entity-registry inventory could not be read.",
                duration_ms=inventories_duration_ms,
            ),
        ]
        coverage.extend(
            self._configuration_coverage(
                snapshot.coverage,
                requested,
                exact_references,
                dynamic_references,
                sanitation_failures=sanitation_failures,
                rebuilt=rebuilt,
                partition=visible_globals,
                partition_dropped=partition_dropped,
                script_row=script_row,
                script_documents=_script_documents(visible_scripts, visible_globals),
            )
        )

        note = _target_reference_note(snapshot, requested, visible_globals)
        if note is not None:
            coverage.append(note)

        # HAMCP-226: name each requested-scope source that hit a bound.
        bounded = bounded_source_entries(
            (
                *getattr(snapshot, "obligations", ()),
                *(
                    visible_scripts.bounded_obligations
                    if visible_scripts is not None
                    else ()
                ),
                *(
                    visible_globals.bounded_obligations
                    if visible_globals is not None
                    else ()
                ),
                *script_terminals,
            ),
            known_secrets=known_secrets,
            source_types=requested,
        )
        bounded = replace(
            bounded,
            entries=tuple(_script_bound(entry) for entry in bounded.entries),
        )

        return IntegrityEvidenceBundle(
            exact_references=exact_references,
            dynamic_references=dynamic_references,
            current_states=current_states,
            entity_registry=entity_registry,
            states_available=states_available,
            registry_available=registry_available,
            coverage=coverage,
            index={
                "fingerprint": snapshot.fingerprint,
                "generation": snapshot.generation,
                "built_at": snapshot.built_at,
                "cache_hit": not rebuilt,
                "refreshed": bool(query.get("refresh_index") and rebuilt),
                "lookup_duration_ms": round(lookup_ms, 3),
                "original_build_duration_ms": round(
                    snapshot.build_duration_ms, 3
                ),
                "current_index_build_duration_ms": round(
                    snapshot.build_duration_ms if rebuilt else 0.0, 3
                ),
                **(
                    self.index.evidence_metadata(snapshot)
                    if callable(getattr(self.index, "evidence_metadata", None))
                    else {}
                ),
            },
            evidence_collection_duration_ms=(time.perf_counter() - started) * 1000,
            dynamic_outside_requested_scope_count=outside_dynamic_count,
            screened_text_count=screened_text_count,
            bounded_sources=bounded,
            orphan_scope_complete=set(requested) == set(SOURCE_TYPES),
            diagnostic_fingerprint=_fold_identity(visible_globals, visible_scripts),
            service_references=service_references,
            service_names=service_names,
            service_check=service_check,
            incomplete_inbound_sources=tuple(
                item.source_type
                for item in coverage
                if item.requested
                and item.completeness != "complete"
                and (
                    (item.source_type in PARTITION_SOURCE_TYPES and visible_globals is not None)
                    or (item.source_type == "script" and script_row is not None)
                )
            ),
        )

    async def _service_name_check(
        self, snapshot, requested, query, current_states, admit,
        visible_scripts=None, visible_globals=None,
    ) -> tuple[list[dict[str, Any]], frozenset[str] | None, dict[str, Any]]:
        """Admit the literal service calls in scope and read the Core list.

        HAMCP-579: the extracted names are a side field of the snapshot, outside
        its fingerprint. The Core service list is read once, and only when a
        literal call is in scope and ``missing_service_reference`` is selected.
        A templated, malformed or ambiguous name is counted and never guessed.
        """

        stored = getattr(snapshot, "service_references", None)
        scope = [item for item in SERVICE_CHECK_SOURCE_TYPES if item in requested]
        selected = MISSING_SERVICE_TYPE in query.get("finding_types", ())
        # A read whose authority was withdrawn withholds only its own references
        # and document counts, as it does for entity references.
        def unavailable(row) -> bool:
            return row is None or row.completeness == "unavailable"

        withheld = {
            "script_reader": visible_scripts is None or unavailable(visible_scripts.coverage),
            "yaml_template": visible_globals is None
            or unavailable(visible_globals.coverage_for("template")),
            "yaml_script": visible_globals is None
            or unavailable(visible_globals.coverage_for("script")),
        }
        origins = {
            "automation": {"automation": "automation"},
            "script": {"script_reader": "script_reader", "yaml": "yaml_script"},
            "template": {"yaml": "yaml_template"},
        }
        stored_documents = dict(stored.documents) if stored is not None else {}
        documents = {
            source_type: sum(
                stored_documents.get(key, 0)
                for key in keys.values()
                if not withheld.get(key, False)
            )
            for source_type, keys in origins.items()
        }
        # A YAML script the current reader also read is the reader's, as in
        # entity analysis; a withdrawn reader hands it back to the YAML copy.
        reader_ids = (
            frozenset()
            if withheld["script_reader"]
            else frozenset(item for item, _ in visible_scripts.source_providers)
        )
        if not withheld["script_reader"] and not withheld["yaml_script"]:
            documents["script"] = max(
                0, documents["script"] - stored_documents.get("yaml_script_shadowed", 0)
            )
        counts: Counter = Counter()
        literal = []
        for reference in stored.references if stored is not None else ():
            if reference.source_type not in scope:
                continue
            key = origins.get(reference.source_type, {}).get(reference.origin)
            if key is None or withheld.get(key, False):
                continue
            if (
                reference.origin == "yaml"
                and reference.source_type == "script"
                and reference.source_id in reader_ids
            ):
                continue
            if reference.service is None:
                counts[(reference.source_type, reference.reason or "unresolved")] += 1
            else:
                counts[(reference.source_type, "literal")] += 1
                literal.append(reference)

        names = None
        list_status = "not_requested"
        admitted: list[dict[str, Any]] = []
        if selected and literal:
            names = await self._service_names()
            list_status = "read" if names is not None else "unavailable"
        elif selected:
            list_status = "not_needed"
        if names is not None:
            for reference in literal:
                await admit(
                    {
                        "service": reference.service,
                        "source_type": reference.source_type,
                        "source_id": reference.source_id,
                        "source_entity_id": reference.source_entity_id,
                        "config_path": reference.config_path,
                        "source_state": (
                            (current_states.get(reference.source_entity_id or "") or {}).get("state")
                            if reference.source_type == "automation"
                            else None
                        ),
                    },
                    reference.source_type,
                    admitted,
                )
        stored_gaps = stored.gaps if stored is not None else {}
        limited = bool(stored_gaps.get("service_reference_limit_exceeded"))
        unwalked = {"template": any(stored_gaps.get(code) for code in TEMPLATE_UNWALKED_GAPS)}
        check = {
            "service_list": list_status,
            "sources": {
                item: {
                    "coverage": (
                        ("bounded" if limited or unwalked.get(item) else "checked")
                        if documents.get(item, 0) > 0
                        else "no_documents_examined"
                    ),
                    "documents_examined": documents.get(item, 0),
                    "literal_references": counts[(item, "literal")],
                    "not_checkable": {
                        reason: counts[(item, reason)]
                        for reason in ("dynamic", "malformed", "ambiguous")
                    },
                }
                for item in scope
            },
            "bounded": {
                str(key)[:64]: int(value)
                for key, value in sorted((stored.gaps if stored is not None else {}).items())[:10]
            },
            "dynamic_names_inferred": False,
        }
        return admitted, names, check

    async def _service_names(self) -> frozenset[str] | None:
        """The registered ``domain.service`` names; ``None`` means unavailable."""

        try:
            rows = await self.rest_client.request("GET", rest_path("/services"))
        except Exception:
            return None
        if not isinstance(rows, list) or len(rows) > MAX_SERVICE_LIST_DOMAINS:
            return None
        names: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                return None
            domain, entries = row.get("domain"), row.get("services")
            if not isinstance(domain, str) or not isinstance(entries, dict):
                return None
            for name in entries:
                if not isinstance(name, str):
                    return None
                names.add(f"{domain}.{name}".lower())
                if len(names) > MAX_SERVICE_NAMES:
                    return None
        return frozenset(names)

    async def _current_states(self) -> tuple[dict[str, dict[str, Any]], int, int]:
        """``(states, withheld rows, withheld text fields)``."""

        value = await self.rest_client.request("GET", rest_path("/states"))
        if not isinstance(value, list):
            raise TypeError("current-state inventory is invalid")
        rows, withheld_rows, withheld_text = await self._sanitized_inventory(
            value, STATE_TEXT_KEYS, "current-state"
        )
        output = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("entity_id") or "").strip().lower()
            if not _canonical_entity_id(entity_id):
                continue
            output[entity_id] = {
                "entity_id": entity_id,
                "state": str(item.get("state") or "")[:128],
                # HAMCP-226: evidence for unavailable references; the rule
                # keeps it only as an ISO 8601 timestamp.
                "last_changed": str(item.get("last_changed") or "")[:64],
            }
        return output, withheld_rows, withheld_text

    async def _entity_registry(self) -> tuple[dict[str, dict[str, Any]], int, int]:
        """``(registry, withheld rows, withheld text fields)``."""

        value = await self.websocket_client.command(
            {"type": "config/entity_registry/list"}
        )
        if not isinstance(value, list):
            raise TypeError("entity-registry inventory is invalid")
        rows, withheld_rows, withheld_text = await self._sanitized_inventory(
            value, REGISTRY_TEXT_KEYS, "entity-registry"
        )
        output = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("entity_id") or "").strip().lower()
            if not _canonical_entity_id(entity_id):
                continue
            output[entity_id] = {
                "entity_id": entity_id,
                "platform": str(item.get("platform") or "")[:128] or None,
                "disabled_by": str(item.get("disabled_by") or "")[:64] or None,
            }
        return output, withheld_rows, withheld_text

    async def _sanitized_inventory(
        self, rows: list[Any], text_keys: tuple[str, ...], label: str
    ) -> tuple[list[Any], int, int]:
        """Project, screen and sanitize an inventory in slices (HAMCP-805, E3).

        Each row is cut to ``entity_id`` and ``text_keys``, the only keys read
        afterwards, before it is screened and sanitized, so attributes the
        read never uses are not walked. A value the read outputs is screened
        and sanitized exactly as before, and its fail-closed result still
        fails the whole inventory; a fail-closed result on a value that is
        never read no longer does. Rows that are not mappings pass through
        unchanged. The sanitizer has no list-length bound, so each output
        value equals the whole-list result; each slice of
        ``INVENTORY_SLICE_ROWS`` rows ends with the cooperative hop.

        Keys that redact to the same text withhold the mapping that holds
        them. Because of the cut, two such unread top-level keys no longer
        withhold their row; inside a read value the value is withheld.
        """

        keep = ("entity_id", *text_keys)
        output: list[Any] = []
        withheld_rows = withheld_text = 0
        for start in range(0, len(rows), INVENTORY_SLICE_ROWS):
            if start:
                await yield_to_due_work()
            projected = [
                {key: item[key] for key in keep if key in item}
                if isinstance(item, dict)
                else item
                for item in rows[start:start + INVENTORY_SLICE_ROWS]
            ]
            screened, slice_rows, slice_text = self._screen_inventory(
                projected, text_keys
            )
            withheld_rows += slice_rows
            withheld_text += slice_text
            safe = sanitize_untrusted_data(
                screened,
                known_secrets=(self.secret, self.ha_token),
                max_string=500,
            )
            if safe.failed_closed or not isinstance(safe.value, list):
                raise TypeError(f"{label} inventory sanitation failed")
            output.extend(safe.value)
        return output, withheld_rows, withheld_text

    def _screen_inventory(
        self, rows: list[Any], text_keys: tuple[str, ...]
    ) -> tuple[list[Any], int, int]:
        """Screen each row's original entity ID and copied text (HAMCP-226).

        Runs before the sanitizer and the cuts below. A withheld entity ID
        drops its row, so that inventory is reported partial; a withheld
        text field keeps its row with the marker in place of the text.
        """

        output, withheld_rows, withheld_text = [], 0, 0
        for item in rows:
            if not isinstance(item, dict):
                output.append(item)
                continue
            screened, withheld_ids, withheld_fields = screen_fields(
                item,
                identifier_keys=("entity_id",),
                text_keys=text_keys,
                known_secrets=(self.secret, self.ha_token),
            )
            if withheld_ids:
                withheld_rows += 1
                continue
            withheld_text += len(withheld_fields)
            output.append(screened)
        return output, withheld_rows, withheld_text

    def _configuration_coverage(
        self,
        source_items,
        requested,
        exact_references,
        dynamic_references,
        *,
        sanitation_failures,
        rebuilt,
        partition=None,
        partition_dropped=None,
        script_row=None,
        script_documents=0,
    ):
        by_source = {item.source_type: item for item in source_items}
        if partition is not None:
            # HAMCP-267: the partition rows replace the snapshot's always
            # unavailable scene, group, template and dashboard rows.
            by_source.update(
                {
                    source_type: row
                    for source_type in PARTITION_SOURCE_TYPES
                    if (row := partition.coverage_for(source_type)) is not None
                }
            )
        if script_row is not None:
            # HAMCP-482: the derived script row replaces the snapshot's.
            by_source["script"] = script_row
        partition_dropped = partition_dropped or {}
        output = []
        for source_type in SOURCE_TYPES:
            selected = source_type in requested
            item = by_source.get(source_type)
            warnings = []
            failed = 0
            from_partition = (
                partition is not None
                and source_type in PARTITION_SOURCE_TYPES
                and item is not None
            )
            if not selected:
                completeness = "not_requested"
                provider = "none"
            elif from_partition:
                completeness = {
                    "complete": "complete",
                    "partial": "partial",
                }.get(item.completeness, "failed")
                provider = partition.provider_for(source_type)
                failed = (
                    max(1, item.failed_item_count)
                    if completeness == "failed"
                    else item.failed_item_count
                )
                warnings.extend(item.warnings)
            elif source_type == "script" and script_row is not None:
                # Derived as ``partial`` or ``failed`` by ``_script_coverage``.
                completeness = item.completeness
                provider = item.provider
                failed = item.failed_item_count
                warnings.extend(item.warnings)
            elif item is None:
                completeness = "not_supported"
                provider = "none"
                warnings.append(
                    f"The dependency index does not supply {source_type} configuration for this analysis."
                )
            elif item.completeness == "complete":
                completeness = "complete"
                provider = item.provider
                warnings.extend(item.warnings)
            elif item.completeness == "partial":
                completeness = "partial"
                provider = item.provider
                failed = item.failed_item_count
                warnings.extend(item.warnings)
            elif source_type in {"automation", "blueprint"} and item.failed_item_count:
                completeness = "failed"
                provider = item.provider
                failed = item.failed_item_count
                warnings.extend(item.warnings)
            else:
                completeness = "not_supported"
                provider = "none"
                warnings.extend(item.warnings)
            dropped = partition_dropped.get(source_type, 0) if selected else 0
            if dropped:
                if completeness == "complete":
                    completeness = "partial"
                warnings.insert(0, f"integrity_partition_reference_limit: {dropped}")
            sanitation_failed = sanitation_failures.get(source_type, 0)
            if sanitation_failed:
                completeness = "partial"
                failed += sanitation_failed
                warnings.append(
                    f"{sanitation_failed} {source_type} evidence record(s) failed closed during sanitization."
                )
            exact = sum(
                _effective_source_type(reference) == source_type
                for reference in exact_references
            )
            dynamic = sum(
                str(reference.get("source_type")) == source_type
                for reference in dynamic_references
            )
            examined = exact + dynamic
            # A row with no script source read keeps its one HAMCP-707 sentence.
            if source_type == "script" and selected and completeness != "not_supported":
                warnings.insert(0, SCRIPT_EXAMINED_WARNING.format(
                    exact=exact, dynamic=dynamic, documents=script_documents))
            output.append(
                IntegritySourceCoverage(
                    source_type,
                    provider,
                    (
                        ProviderCapability.AUTOMATION_CONFIG.value
                        if source_type == "automation"
                        else ProviderCapability.BLUEPRINT_SOURCE.value
                        if source_type == "blueprint"
                        else str(item.provider_capability)
                        if from_partition
                        else f"{source_type}_configuration"
                    ),
                    completeness,
                    requested=selected,
                    required_for_assessment=selected,
                    items_examined=examined,
                    failed_items=failed,
                    warnings=warnings[:10],
                    duration_ms=(
                        float(item.duration_ms)
                        if rebuilt and item is not None
                        else 0.0
                    ),
                    cached_provenance=not rebuilt,
                    original_index_build_duration_ms=(
                        float(item.duration_ms) if item is not None else None
                    ),
                )
            )
        return output


def _inventory_coverage(
    source_type, capability, *, available, examined, withheld, failure, duration_ms
) -> IntegritySourceCoverage:
    warnings = [] if available else [failure]
    if withheld:
        warnings.append(
            f"{withheld} {source_type} record(s) were withheld whole by the credential screen; the inventory is partial."
        )
    return IntegritySourceCoverage(
        source_type,
        "direct_ha_api",
        capability,
        "failed" if not available else "partial" if withheld else "complete",
        items_examined=examined,
        failed_items=withheld if available else 1,
        warnings=warnings,
        duration_ms=duration_ms,
    )


def _diagnostic_identity(index) -> str:
    """HAMCP-267: the visible diagnostic identity of the committed index.

    HAMCP-482: the visible script diagnostic is folded in, so a cursor or
    commit refuses when only script evidence changed.
    """

    snapshot = getattr(index, "snapshot", None)
    global_sources = getattr(snapshot, "global_sources", None)
    scripts = getattr(snapshot, "script_diagnostics", None)
    return _fold_identity(
        global_sources.visible() if global_sources is not None else None,
        scripts.visible() if scripts is not None else None,
    )


TARGET_REFERENCE_NOTE = "target_references"


def _target_reference_note(snapshot, requested, visible_globals) -> IntegritySourceCoverage | None:
    """HAMCP-619 (E4b C): a coverage note on the device, area, floor and label targets.

    Integrity raises no finding for a target: the note carries the counts,
    the reasons the read is partial and the unknown ids, for the service calls
    in the requested scope.  It is not required for assessment and is kept out
    of the evidence fingerprint.  No note when no such call is in scope.
    """

    references = getattr(snapshot, "target_references", None)
    if references is None:
        return None
    # The current script reader's targets are read; a withdrawn reader's are not.
    reader = target_reader_ids(snapshot)
    summary = target_reference_summary(
        references, requested,
        withheld=target_withheld_yaml(visible_globals),
        reader=reader,
        reader_scripts=0 if reader is not None else references.documents.get("script_reader", 0),
        dashboard_documents=target_dashboard_documents(visible_globals),
    )
    if not summary["steps"]:
        return None
    return IntegritySourceCoverage(
        TARGET_REFERENCE_NOTE,
        "dependency_index",
        TARGET_REFERENCE_NOTE,
        "partial" if summary["reasons"] else "complete",
        requested=True,
        required_for_assessment=False,
        items_examined=summary["steps"],
        failed_items=summary["dynamic_steps"],
        warnings=target_summary_warnings(summary),
    )


def _fold_identity(global_sources, scripts) -> str:
    """The partition fingerprint, extended by the script fingerprint if any."""

    base = global_sources.fingerprint if global_sources is not None else ""
    if scripts is None:
        return base
    return hashlib.sha256(
        json.dumps([base, scripts.fingerprint], separators=(",", ":")).encode()
    ).hexdigest()


def _finding_key(item) -> tuple[str, str, str, str]:
    """HAMCP-482: the ``entity_dependency_analysis`` call precedence key."""

    return (item.source_type, item.source_id, item.config_path, item.target_entity_id)


def _script_terminal(item, reason_code: str) -> GlobalBoundedTerminal:
    """A script source past an integrity script budget, for ``bounded_sources``."""

    return GlobalBoundedTerminal(
        "script", item.source_id, item.source_entity_id, reason_code
    )


def _script_bound(entry: dict[str, Any]) -> dict[str, Any]:
    """Name the integrity script budget an entry overran (read, not restated)."""

    names = {
        SCRIPT_REFERENCE_LIMIT: "MAX_SCRIPT_REFERENCES",
        SCRIPT_DYNAMIC_REFERENCE_LIMIT: "MAX_SCRIPT_DYNAMIC_REFERENCES",
    }
    name = names.get(entry.get("reason_code"))
    if name is None:
        return entry
    return {**entry, "bound": name, "bound_value": int(globals()[name])}


def _script_coverage(scripts, global_sources, yaml_scripts, dropped):
    """HAMCP-482: the script row from the visible diagnostic and YAML scripts.

    ``partial`` while any authorized script evidence remains, including a
    YAML script read with no entity reference; ``failed`` when the diagnostic
    is unavailable and no YAML script was read. Never ``unavailable``: the public enum has no such value.
    ``None`` when neither source exists, which keeps the snapshot row.
    """

    diagnostic = scripts.coverage if scripts is not None else None
    # HAMCP-806(b): a dynamic location the diagnostic analysed is counted once.
    yaml_row = yaml_script_row(scripts, global_sources)
    if diagnostic is None and yaml_row is None:
        return None
    readable = ("complete", "partial")
    diagnostic_ok = diagnostic is not None and diagnostic.completeness in readable
    # Cursor r1 HAMCP482-R1-02: a YAML script read contributes even when it
    # has no entity reference (a device or area target is not resolved).
    yaml_read = (
        (global_sources.profile.get("yaml") or {}).get("script_sources", 0)
        if global_sources is not None
        else 0
    )
    yaml_ok = (
        yaml_row is not None
        and yaml_row.completeness in readable
        and yaml_row.provider != "none"
        and (bool(yaml_scripts) or yaml_read > 0)
    )
    providers = [
        *(diagnostic.provider.split("+") if diagnostic_ok else ()),
        *((yaml_row.provider,) if yaml_ok else ()),
    ]
    provider = "+".join(name for name in dict.fromkeys(providers) if name != "none")
    failed = sum(
        row.failed_item_count for row in (diagnostic, yaml_row) if row is not None
    )
    gaps = list(diagnostic.warnings) if diagnostic is not None else [
        *SCRIPT_GAPS, NO_SCRIPT_DIAGNOSTIC_WARNING
    ]
    usable = diagnostic_ok or yaml_ok
    return replace(
        diagnostic if diagnostic is not None else yaml_row,
        source_type="script",
        provider=provider or "none",
        provider_capability="script_configuration",
        completeness="partial" if usable else "failed",
        failed_item_count=failed if usable else max(1, failed),
        warnings=[
            *(f"{reason}: {count}" for reason, count in sorted(dropped.items())),
            *gaps[: len(SCRIPT_GAPS)],
            *(yaml_row.warnings if yaml_row is not None else ()),
            *gaps[len(SCRIPT_GAPS):],
        ],
    )


def _script_documents(scripts, global_sources) -> int:
    """HAMCP-806(c): the script documents read, a script read by both once."""

    loaded = {key for key, _ in scripts.source_providers} if scripts is not None else set()
    yaml = {key for key, _, _ in global_sources.script_dynamic} if global_sources is not None else set()
    return len(loaded | yaml)


def _effective_source_type(item: dict[str, Any]) -> str:
    return (
        "blueprint"
        if str(item.get("relation") or "").startswith("blueprint")
        else str(item.get("source_type") or "unknown")
    )


def _canonical_entity_id(value: str) -> bool:
    from ..dependency.extraction import valid_entity_id

    return value == value.lower() and valid_entity_id(value)
