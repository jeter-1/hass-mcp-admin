"""Direct Home Assistant evidence provider for dependency index construction."""

from __future__ import annotations

from abc import abstractmethod
import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import hashlib
import heapq
import hmac
import json
import math
from pathlib import Path
import re
import time
from typing import Any, Iterable

from ..bulk_executor import run_bulk
from ..clients.paths import rest_path
from ..clients.rest import ExpectedHttpStatus
from ..clients.websocket import batch_command_allowed
from ..cooperative import yield_to_due_work
from ..facilitation import EvidenceReference
from ..observability import METRICS
from ..logging_config import redact_data
from ..untrusted_text import screen
from ..providers import (
    EngineeringEvidenceProvider,
    EvidenceRequest,
    ProviderCapability,
    ProviderCompleteness,
    ProviderCoverage,
    ProviderResult,
)
from .extraction import (
    EXPAND_LOOKUP_MODEL,
    MAX_EXPAND_MEMBERS_PER_ENTITY,
    MAX_EXPAND_SNAPSHOT_ENTITIES,
    ExpandEntitySnapshotEvidence,
    ExpandSnapshotEvidence,
    ExpandStateRejectionEvidence,
    LABEL_LOOKUP_MODEL,
    discharge_resolved_blueprint_source_obligation,
    expand_state_rejection_entity_id,
    extract_document_with_obligations,
    MAX_SERVICE_REFERENCES,
    extract_service_references,
    extract_target_steps,
    MAX_TARGET_STEPS,
    build_target_references,
    target_membership,
    make_coverage_failure_obligation,
    project_obligations,
    resolve_literal_label_obligations,
    resolve_blueprint_roles,
    valid_entity_id,
)
from .state_trigger_values import extract_state_trigger_values
from .models import (
    AutomationReadFailure,
    AutomationActionRiskProfile,
    DependencyScanResult,
    LABEL_SELECTOR_AUTHORITY_MODEL,
    LABEL_SELECTOR_DIAGNOSTIC_MODEL,
    LabelSelectorAuthorityEvidence,
    OBLIGATION_LEDGER_MODEL,
    SOURCE_TYPES,
    ServiceReference,
    ServiceReferences,
    SourceCoverageItem,
    TARGET_KINDS,
    TargetReferences,
    TargetStep,
)


MAX_AUTOMATION_SOURCES = 1_000
# HAMCP-209: governed automation writes awaiting verified reload agreement.
MAX_PENDING_AUTOMATION_WRITES = 256
# HAMCP-212: governed script writes, journaled the same way.
MAX_PENDING_SCRIPT_WRITES = 256
LOADED_AUTOMATION_SOURCE = "loaded_websocket"
STORED_AUTOMATION_SOURCE = "stored_rest"
LOADED_FALLBACK_REASONS = frozenset({
    "blueprint_instance",
    "loaded_entity_unavailable",
    "loaded_config_unreadable",
    "loaded_identity_mismatch",
    "pending_write_reload",
    "loaded_source_unavailable",
    "loaded_source_unsupported",
})
# A stored read for these reasons is exact regardless of reload timing.
_STABLE_LOADED_REASONS = frozenset({
    "blueprint_instance",
    "loaded_entity_unavailable",
})
# HAMCP-209 (M1): for these reasons the running configuration could not be
# read, so a successful stored read does not prove what is loaded. The build
# is partial with LOADED_CONFIG_UNAVAILABLE for each such automation.
# ``loaded_source_unsupported`` (a client with no batch read) is not here:
# there is no loaded source to fail, and the stored-only build is the
# pre-HAMCP-209 path unchanged.
_UNVERIFIED_LOADED_REASONS = frozenset({
    "loaded_config_unreadable",
    "loaded_identity_mismatch",
    "loaded_source_unavailable",
})
LOADED_CONFIG_UNAVAILABLE = "loaded_config_unavailable"
# HAMCP-209 (M2): a journaled write this build could not account for.
PENDING_WRITE_UNRECONCILED = "pending_write_unreconciled"


def _script_source_profile(diagnostics, overflow_count: int) -> dict[str, Any]:
    """HAMCP-212: script source counts beside the automation ones."""

    profile = diagnostics.profile if diagnostics is not None else {}
    journal = profile.get("pending_write_journal", {})
    return {
        "script_config_source": profile.get("script_config_source", "none"),
        "script_config_source_counts": dict(profile.get("script_config_source_counts", {})),
        "script_stored_config_fallback_reasons": dict(profile.get("stored_config_fallback_reasons", {})),
        "script_loaded_config_unavailable": profile.get(LOADED_CONFIG_UNAVAILABLE, 0),
        "script_pending_write_journal": {**journal, "overflow_write_count": overflow_count},
    }


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


MAX_LABEL_REGISTRY_ENTRIES = 1_000
MAX_LABEL_MEMBERSHIP = 128
MAX_LITERAL_LABEL_SELECTORS = 256
MAX_ENTITY_LABELS = 64
MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES = 65_536
MAX_ENTITY_REGISTRY_CANONICAL_RECORD_NODES = 4_096
MAX_ENTITY_REGISTRY_CANONICAL_RECORD_DEPTH = 64
MAX_ENTITY_REGISTRY_CANONICAL_TOTAL_BYTES = 16_777_216
MAX_BLUEPRINT_RESOLUTION_NODES = 10_000
MAX_BLUEPRINT_RESOLUTION_DEPTH = 64
MAX_BLUEPRINT_SOURCE_BYTES = 1_048_576
MAX_EXPAND_SOURCE_DOMAIN_LENGTH = 64
CANONICAL_EXPAND_SOURCE_DOMAIN = re.compile(
    r"(?=.*[a-z])[a-z0-9]+(?:_[a-z0-9]+)*", re.ASCII
)


@dataclass(frozen=True)
class LabelMembershipEvidence:
    """Bounded selector-local label lookup and membership evidence.

    Iteration preserves the historical five-value internal test contract.
    New production code consumes ``selector_complete`` explicitly so one
    malformed but provably unrelated entity-registry record cannot poison
    every literal label selector.
    """

    memberships: dict[str, tuple[str, ...]]
    fingerprints: dict[str, str]
    truncated: tuple[str, ...]
    lookup_resolutions: dict[str, tuple[str, str | None]]
    selector_complete: dict[str, bool]
    selector_authority: dict[str, LabelSelectorAuthorityEvidence]
    complete: bool

    def _legacy_values(self) -> tuple[Any, ...]:
        return (
            self.memberships,
            self.fingerprints,
            self.truncated,
            self.lookup_resolutions,
            self.complete,
        )

    def __iter__(self):
        return iter(self._legacy_values())

    def __len__(self) -> int:
        return 5

    def __getitem__(self, index):
        return self._legacy_values()[index]


def _valid_expand_source_domain(value: Any) -> bool:
    """Return whether registry source authority is already canonical."""

    return bool(
        isinstance(value, str)
        and 0 < len(value) <= MAX_EXPAND_SOURCE_DOMAIN_LENGTH
        and CANONICAL_EXPAND_SOURCE_DOMAIN.fullmatch(value)
    )


def _bounded_provider_identity(
    value: Any,
    *,
    secret: str,
    limit: int = 160,
) -> str | None:
    if value is None:
        return None
    raw = str(value)
    safe = redact_data(raw, secret=secret, max_string=limit)
    if isinstance(safe, str) and safe == raw and len(raw) <= limit:
        return safe
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


# HAMCP-209 (H1): the effect projection echoes automation values into analysis
# output and persisted plans. A value is shown verbatim only when Home
# Assistant's own registries hold it (an entity, device, area, floor or label
# ID; a domain or service; a data key of that service's schema), or when it
# is a number, a JSON literal or a fixed enum word, and the shared sanitizer
# leaves it unchanged. Every other value is shown as a digest. The raw effect,
# profile and index fingerprints are computed upstream from the raw values and
# are unchanged; the helper's aggregate evidence fingerprint covers the
# displayed values and so changes when a value is digested.
#
# HAMCP-542: a value under a free-form field (a text, template or object
# selector, or no selector; Core 2026.11.3 gives alarm_control_panel and lock
# ``code`` a text selector) is a possible credential and is shown only as the
# fixed withheld marker, whatever its type. governance/risk.py withholds exact
# credential leaf names (code, pin, passcode, password, access_code) the same
# way. Every digest shown here, and every fingerprint upstream, is keyed with
# the installation secret, so a short value cannot be recovered by brute force.
_GENERATED_EFFECT_DIGEST = re.compile(
    r"(?:sha256|dynamic_sha256|oversized_sha256|overflow_sha256):[0-9a-f]{64}",
    re.ASCII,
)
_EFFECT_NUMBER = re.compile(
    r"-?[0-9]{1,15}(?:\.[0-9]{1,15})?(?:e[+-]?[0-9]{1,3})?", re.ASCII
)
# Selector -> registry kind whose membership admits the value.
_EFFECT_TARGET_KIND = {
    "entity_id": "entity",
    "target": "entity",
    "device_id": "device",
    "area_id": "area",
    "floor_id": "floor",
    "label_id": "label",
}
_EFFECT_TARGET_SELECTORS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")
# The fixed field spellings the projection appends to a step path, and the
# selector each one carries (governance/risk.py ``_target_selectors``).
_EFFECT_TARGET_FIELDS = (
    *((f"target.{selector}", selector) for selector in _EFFECT_TARGET_SELECTORS),
    ("data.entity_id", "entity_id"),
    ("target", "target"),
    ("scene", "entity_id"),
    ("event", "event_type"),
    *((selector, selector) for selector in _EFFECT_TARGET_SELECTORS),
)
_EFFECT_TARGET_ENUM = frozenset({"all", "none"})
# Generated by the projection itself; its value is always a digest.
_EFFECT_DIGEST_ONLY_SELECTORS = frozenset({"event_type"})
_EFFECT_DATA_PATH = re.compile(
    r"(?P<step>.*\])\.(?P<container>data|data_template|event_data)"
    r"\.(?P<key>[^.\[\]]+)(?:\[[0-9]{1,6}\])*",
    re.DOTALL,
)
_EFFECT_INDEX_SUFFIX = re.compile(r"\[[0-9]{1,6}\]\Z", re.ASCII)
_EFFECT_DATA_ENUM = frozenset({
    "off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only",
    "none", "eco", "away", "boost", "comfort", "home", "sleep", "activity",
})
_EFFECT_JSON_LITERALS = frozenset({"null", "true", "false"})
EFFECT_DISPLAY_REGISTRY_KINDS = ("entity", "device", "area", "floor", "label")
# Registry reads used only for display admission:
# kind -> (command, ID key, request operation name).
_EFFECT_DISPLAY_REGISTRY_COMMANDS = {
    "device": ("config/device_registry/list", "id", "effect_display_device_registry"),
    "area": ("config/area_registry/list", "area_id", "effect_display_area_registry"),
    "floor": ("config/floor_registry/list", "floor_id", "effect_display_floor_registry"),
    "label": ("config/label_registry/list", "label_id", "effect_display_label_registry"),
}
MAX_EFFECT_DISPLAY_REGISTRY_ENTRIES = 20_000
MAX_EFFECT_DISPLAY_SERVICES = 10_000
MAX_EFFECT_DISPLAY_SERVICE_FIELDS = 100_000
EFFECT_DISPLAY_UNVERIFIED_WARNING = (
    "Home Assistant registry data for effect display was unavailable; "
    "{count} automation profile(s) show unverified values as digests."
)


def _string_leaves_by_folded_text(value: Any) -> dict[str, set[str]]:
    """Map each lowercased string leaf to its original spellings."""

    leaves: dict[str, set[str]] = defaultdict(set)
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            leaves[item.lower()].add(item)
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return leaves


# Must equal governance.risk.HELPER_EFFECT_WITHHELD (asserted by the tests).
_EFFECT_WITHHELD = "withheld"
# Selector kinds whose value is free text, so a number there may be a code.
_EFFECT_FREEFORM_SELECTORS = frozenset({"object", "template", "text"})
# Reviewed exceptions: a text selector that holds an ordinary number. Core
# 2026.11.3 (92da9f15) homeassistant/components/number/services.yaml declares
# ``set_value.value`` with ``selector: text:`` and ``example: 42``.
_EFFECT_NUMERIC_TEXT_FIELDS = frozenset({("number.set_value", "value")})


def _effect_digest(value: str, key: bytes) -> str:
    return "redacted_sha256:" + hmac.new(
        key, value.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _effect_field_withheld(service: str, key: str, field: Any) -> bool:
    """Whether a registered data field's value is shown only as withheld."""

    if (service, key) in _EFFECT_NUMERIC_TEXT_FIELDS:
        return False
    selector = field.get("selector") if isinstance(field, dict) else None
    if not isinstance(selector, dict) or not selector:
        return True
    return any(
        not isinstance(kind, str) or kind in _EFFECT_FREEFORM_SELECTORS
        for kind in selector
    )


@dataclass(frozen=True)
class _EffectDisplayRegistry:
    """Registry membership that admits a displayed effect value.

    ``members`` holds the lowercased IDs of each kind. ``complete`` is true for
    a kind only when its authoritative registry was read; otherwise a value
    that is not a member cannot be shown and is reported as unverified.
    ``services`` maps each registered ``domain.service`` to its schema data
    keys, or is ``None`` when the service registry could not be read.
    ``withheld_fields`` maps a service to the keys whose values are shown
    only as withheld (HAMCP-542).
    """

    members: dict[str, frozenset[str]]
    complete: dict[str, bool]
    services: dict[str, frozenset[str]] | None
    domains: frozenset[str]
    sources: dict[str, Any]
    withheld_fields: dict[str, frozenset[str]] | None = None


def _service_registry_schema(
    rows: Any,
) -> tuple[
    frozenset[str], dict[str, frozenset[str]], dict[str, frozenset[str]]
] | None:
    """Validate and bound ``GET /services``; ``None`` means unavailable.

    Returns the domains, each service's data keys, and each service's keys
    whose values are withheld (``_effect_field_withheld``).
    """

    if not isinstance(rows, list) or len(rows) > MAX_EFFECT_DISPLAY_SERVICES:
        return None
    domains: set[str] = set()
    services: dict[str, frozenset[str]] = {}
    withheld: dict[str, frozenset[str]] = {}
    field_total = 0
    for row in rows:
        if not isinstance(row, dict):
            return None
        domain, entries = row.get("domain"), row.get("services")
        if not isinstance(domain, str) or not isinstance(entries, dict):
            return None
        domains.add(domain)
        for name, schema in entries.items():
            if not isinstance(name, str) or not isinstance(schema, dict):
                return None
            service = f"{domain}.{name}"
            keys: set[str] = set()
            withheld_keys: set[str] = set()
            pending = [schema.get("fields") or {}]
            while pending:
                fields = pending.pop()
                if not isinstance(fields, dict):
                    return None
                for key, field in fields.items():
                    field_total += 1
                    if not isinstance(key, str) or field_total > MAX_EFFECT_DISPLAY_SERVICE_FIELDS:
                        return None
                    if isinstance(field, dict) and isinstance(field.get("fields"), dict):
                        # A collapsible section groups data keys; it is not one.
                        pending.append(field["fields"])
                    else:
                        keys.add(key)
                        if _effect_field_withheld(service, key, field):
                            withheld_keys.add(key)
            services[service] = frozenset(keys)
            withheld[service] = frozenset(withheld_keys)
            if len(services) > MAX_EFFECT_DISPLAY_SERVICES:
                return None
    return frozenset(domains), services, withheld


def _registry_identifiers(rows: Any, key: str) -> frozenset[str] | None:
    """Validate and bound one registry list; ``None`` means unavailable."""

    if not isinstance(rows, list) or len(rows) > MAX_EFFECT_DISPLAY_REGISTRY_ENTRIES:
        return None
    values: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str):
            return None
        values.add(row[key].lower())
    return frozenset(values)


async def _read_effect_display_registry(
    request,
    rest_client,
    websocket_client,
    *,
    metadata: dict[str, Any],
    entity_registry: list[Any],
    entity_registry_complete: bool,
    effect_targets: Iterable[str],
    registry_reads: _RegistryReads | None = None,
) -> _EffectDisplayRegistry:
    """Read the registries that admit displayed values, failing closed.

    Every source is one Engineering already reads elsewhere. The entity
    registry already read by the scan supplies entity, device, area and label
    IDs; the device, area, floor and label registries are read only when a
    target of that kind is not already known from it, through the build's
    shared ``registry_reads`` (HAMCP-619) so the target index reuses them.
    """

    if registry_reads is None:
        registry_reads = _RegistryReads(request, websocket_client)

    entries = [entry for entry in entity_registry if isinstance(entry, dict)]
    members: dict[str, set[str]] = {
        "entity": {str(key).lower() for key in metadata},
        "device": set(),
        "area": set(),
        "floor": set(),
        "label": set(),
    }
    platforms: set[str] = set()
    for entry in entries:
        for kind, value in (("device", entry.get("device_id")), ("area", entry.get("area_id"))):
            if isinstance(value, str) and value:
                members[kind].add(value.lower())
        labels = entry.get("labels")
        for label in labels if isinstance(labels, list) else ():
            if isinstance(label, str) and label:
                members["label"].add(label.lower())
        platform = entry.get("platform")
        if isinstance(platform, str) and platform:
            platforms.add(platform)
    needed: set[str] = set()
    for token in effect_targets:
        parts = token.split("|", 2)
        kind = _EFFECT_TARGET_KIND.get(parts[1]) if len(parts) == 3 else None
        if (
            kind in _EFFECT_DISPLAY_REGISTRY_COMMANDS
            and not _GENERATED_EFFECT_DIGEST.fullmatch(parts[2])
            and parts[2] not in members[kind]
        ):
            needed.add(kind)

    async def read_services():
        try:
            return _service_registry_schema(
                await request(
                    "effect_display_service_registry",
                    lambda: rest_client.request("GET", rest_path("/services")),
                )
            )
        except Exception:
            return None

    async def read_kind(kind: str):
        _, key, operation = _EFFECT_DISPLAY_REGISTRY_COMMANDS[kind]
        succeeded, rows = await registry_reads.read(kind, operation)
        return _registry_identifiers(rows, key) if succeeded else None

    kinds = sorted(needed)
    service_schema, *kind_results = await asyncio.gather(
        read_services(), *(read_kind(kind) for kind in kinds)
    )
    complete = {kind: False for kind in EFFECT_DISPLAY_REGISTRY_KINDS}
    complete["entity"] = entity_registry_complete
    sources: dict[str, Any] = {
        "entity": {
            "sources": ["states", "config/entity_registry/list"],
            "complete": entity_registry_complete,
        },
    }
    for kind in ("device", "area", "floor", "label"):
        command = _EFFECT_DISPLAY_REGISTRY_COMMANDS[kind][0]
        read = "not_needed"
        if kind in needed:
            result = kind_results[kinds.index(kind)]
            if result is None:
                read = "unavailable"
            else:
                read = "complete"
                complete[kind] = True
                members[kind] |= result
        sources[kind] = {
            "sources": (
                ["config/entity_registry/list", command]
                if kind != "floor"
                else [command]
            ),
            "registry_read": read,
        }
    domains = {key.split(".", 1)[0] for key in members["entity"]} | platforms
    services = None
    withheld_fields = None
    if service_schema is not None:
        registered_domains, services, withheld_fields = service_schema
        domains |= registered_domains
    sources["service"] = {
        "sources": ["GET /services"],
        "registry_read": "complete" if services is not None else "unavailable",
    }
    return _EffectDisplayRegistry(
        members={kind: frozenset(values) for kind, values in members.items()},
        complete=complete,
        services=services,
        domains=frozenset(domains),
        sources=sources,
        withheld_fields=withheld_fields,
    )


def _effect_step_paths(config: Any) -> dict[str, dict[str, Any]]:
    """Every action step path the effect projection can emit, with its step."""

    from ..governance.risk import _action_roots, _action_steps

    if not isinstance(config, dict):
        return {}
    return {
        path: step
        for root_path, root in _action_roots(config)
        for path, step in _action_steps(root, root_path)
    }


def _schema_withheld_field(registry: _EffectDisplayRegistry | None):
    """The (service, key) predicate for fields withheld by schema (HAMCP-542).

    It is true where ``_EffectDisplayFilter`` shows a registered field only as
    withheld, and fails closed where the schema is unknown: no service
    registry, or a service it does not list (a template, say).  The
    consequence profile then keys every digest over such a field with the
    withheld key.
    """

    def withheld(service: Any, key: str) -> bool:
        if key in _EFFECT_TARGET_SELECTORS:
            return False
        services = registry.services if registry is not None else None
        fields = (
            services.get(service)
            if services is not None and isinstance(service, str)
            else None
        )
        if fields is None:
            return True
        if key not in fields:
            return False
        facts = (registry.withheld_fields or {}).get(service)
        return facts is None or key in facts

    return withheld


def _has_schema_withheld_field(config: Any, withheld) -> bool:
    """Whether any action-like node's data holds a field the predicate withholds.

    Every node with an ``action`` or ``service`` key counts, as in the
    structure fingerprint, not only the steps the projection emits.
    """

    from ..governance.risk import _walk

    for step in _walk(config):
        if not isinstance(step, dict) or (
            "action" not in step and "service" not in step
        ):
            continue
        service = step.get("action") or step.get("service")
        for container in ("data", "data_template"):
            data = step.get(container)
            if isinstance(data, dict) and any(
                withheld(service, str(key)) for key in data
            ):
                return True
    return False


class _EffectDisplayFilter:
    """Allowlist for automation values shown verbatim in an effect projection.

    A token's path must be a step path the projection emits for this exact
    configuration, followed by one of its fixed field spellings; a data key
    must be in the step's registered service schema (or be a target key).
    A target value must be a registered ID of its selector's kind; a service
    or domain must be registered. Numbers, JSON literals and fixed enum words
    (enum words only when configured literally) need no registry. Every
    verbatim value must also be left unchanged by the shared sanitizer,
    including the provider's known secret. A digest token is shown as
    generated only when its text is not itself a configuration string.

    ``unverified`` becomes true when a value was digested because the registry
    that could admit it was unavailable; the profile is then marked
    presentation-truncated (display partial).
    """

    def __init__(
        self,
        config: Any,
        *,
        secret: str,
        registry: _EffectDisplayRegistry,
        digest_key: bytes,
        withheld_digest_key: bytes,
    ):
        self._digest_key = digest_key
        self._withheld_digest_key = withheld_digest_key
        self._leaves = _string_leaves_by_folded_text(config)
        self._literals = {
            spelling for spellings in self._leaves.values() for spelling in spellings
        }
        self._secret = secret
        self._registry = registry
        self._steps = _effect_step_paths(config)
        self.unverified = False

    def _clean(self, value: str) -> bool:
        spellings = {value, *self._leaves.get(value.lower(), ())}
        return all(
            redact_data(spelling, secret=self._secret) == spelling
            for spelling in spellings
        )

    def _generated(self, value: str) -> bool:
        return bool(
            _GENERATED_EFFECT_DIGEST.fullmatch(value)
            and value.lower() not in self._leaves
        )

    def _member(self, kind: str, value: str) -> bool:
        if value in self._registry.members[kind]:
            return self._clean(value)
        if not self._registry.complete[kind]:
            self.unverified = True
        return False

    def _target_selector(self, item_path: str) -> str | None:
        """The selector the projection writes for this path, if structural."""

        base = _EFFECT_INDEX_SUFFIX.sub("", item_path)
        for field, selector in _EFFECT_TARGET_FIELDS:
            suffix = "." + field
            if base.endswith(suffix) and base[: -len(suffix)] in self._steps:
                return selector
        return None

    def _digest(self, value: str) -> str:
        # HAMCP-542: ``digest_key`` derives from the connector-known secret.
        # A value the sanitizer flags is credential-like, so it is digested
        # under the per-process withheld key no caller holds.
        key = (
            self._digest_key
            if self._clean(value)
            else self._withheld_digest_key
        )
        return _effect_digest(value, key)

    def _data_path(self, path: str) -> str | None:
        """``None`` for a path that is not admitted, else how its value shows.

        ``"withheld"`` means a free-form field (HAMCP-542); ``"value"`` means
        the value may be shown when it passes the value checks.
        """

        match = _EFFECT_DATA_PATH.fullmatch(path)
        step = self._steps.get(match["step"]) if match else None
        if step is None:
            return None
        key = match["key"]
        if match["container"] == "event_data":
            return None
        if key in _EFFECT_TARGET_SELECTORS:
            return "value" if self._clean(key) else None
        services = self._registry.services
        if services is None:
            self.unverified = True
            return None
        service = step.get("action") or step.get("service")
        fields = services.get(service) if isinstance(service, str) else None
        if fields is None or key not in fields or not self._clean(key):
            return None
        withheld = (self._registry.withheld_fields or {}).get(service)
        # Fail closed: a schema without withheld-field facts withholds all.
        if withheld is None or key in withheld:
            return "withheld"
        return "value"

    def target(self, token: str) -> str:
        parts = token.split("|", 2)
        if len(parts) != 3 or self._target_selector(parts[0]) != parts[1]:
            return self._digest(token)
        path, selector, value = parts
        prefix = f"{path}|{selector}|"
        if self._generated(value):
            return token
        if selector in _EFFECT_DIGEST_ONLY_SELECTORS:
            return prefix + self._digest(value)
        kind = _EFFECT_TARGET_KIND[selector]
        if kind == "entity" and value in _EFFECT_TARGET_ENUM:
            if value in self._literals and self._clean(value):
                return token
        elif self._member(kind, value):
            return token
        return prefix + self._digest(value)

    def data(self, token: str) -> str:
        if self._generated(token):
            return token
        path, found, value = token.partition("=")
        admitted = self._data_path(path) if found else None
        if admitted is None:
            return self._digest(token)
        # HAMCP-542: before any value check, so no digest of a free-form
        # value is shown either.
        if admitted == "withheld" or value == _EFFECT_WITHHELD:
            return f"{path}={_EFFECT_WITHHELD}"
        if self._generated(value):
            return token
        if (
            value in _EFFECT_JSON_LITERALS
            or _EFFECT_NUMBER.fullmatch(value)
            or (value in _EFFECT_DATA_ENUM and value in self._literals)
        ) and self._clean(value):
            return token
        return f"{path}=" + self._digest(value)

    def service(self, value: str) -> str:
        if self._generated(value):
            return value
        services = self._registry.services
        if services is None:
            self.unverified = True
        elif value in services and self._clean(value):
            return value
        return self._digest(value)

    def domain(self, value: str) -> str:
        if self._generated(value):
            return value
        if value in self._registry.domains:
            if self._clean(value):
                return value
        elif self._registry.services is None:
            self.unverified = True
        return self._digest(value)


class DependencySourceProvider(EngineeringEvidenceProvider):
    provider_id = "dependency_source_provider"
    capabilities = frozenset({ProviderCapability.DEPENDENCY_ANALYSIS})

    @abstractmethod
    async def scan(self) -> DependencyScanResult:
        raise NotImplementedError


def _merged_service_references(
    automation: ServiceReferences, script_diagnostics, yaml_sources
) -> ServiceReferences:
    """The automation, script and YAML service names as one side field.

    HAMCP-579: each reference keeps the read that supplied it (``origin``), so
    a read whose authority is later withdrawn withholds only its own
    references.  A YAML script that a script reader also read is kept here;
    the integrity query skips it only while that reader is current, as entity
    analysis does.  A YAML source whose read failed contributes nothing.
    ``documents`` is keyed by origin; ``yaml_script_shadowed`` counts the YAML
    scripts the reader covers.  Every origin counts against one total cap, and
    each reference past it is counted in ``service_reference_limit_exceeded``.
    """

    references = list(automation.references[:MAX_SERVICE_REFERENCES])
    dropped = len(automation.references) - len(references)
    documents = {"automation": automation.documents.get("automation", 0)}
    gaps = dict(automation.gaps)
    reader_ids: set[str] = set()

    def merge(extra: ServiceReferences | None, origin: str):
        nonlocal dropped
        if extra is None:
            return
        for code, count in extra.gaps.items():
            gaps[code] = gaps.get(code, 0) + count
        for item in extra.references:
            if len(references) >= MAX_SERVICE_REFERENCES:
                dropped += 1
                continue
            references.append(replace(item, origin=origin))

    if script_diagnostics is not None and script_diagnostics.service_references is not None:
        reader_ids = {item for item, _ in script_diagnostics.source_providers}
        documents["script_reader"] = script_diagnostics.service_references.documents.get("script", 0)
        merge(script_diagnostics.service_references, "script_reader")
    if yaml_sources is not None and yaml_sources.service_references is not None:
        extra = yaml_sources.service_references
        failed = {
            source_type
            for source_type, row in (
                ("template", yaml_sources.template_coverage),
                ("script", yaml_sources.script_coverage),
            )
            if row.completeness == "unavailable"
        }
        kept = ServiceReferences(
            references=tuple(item for item in extra.references if item.source_type not in failed),
            documents={},
            gaps=extra.gaps,
        )
        documents["yaml_template"] = 0 if "template" in failed else extra.documents.get("template", 0)
        documents["yaml_script"] = 0 if "script" in failed else len(yaml_sources.script_ids)
        documents["yaml_script_shadowed"] = (
            0 if "script" in failed
            else len([item for item in yaml_sources.script_ids if item in reader_ids])
        )
        merge(kept, "yaml")
    if dropped:
        gaps["service_reference_limit_exceeded"] = (
            gaps.get("service_reference_limit_exceeded", 0) + dropped
        )
    return ServiceReferences(
        references=tuple(references), documents=documents, gaps=gaps,
    )


#: HAMCP-619: the rows one target registry read may return.
MAX_TARGET_REGISTRY_ROWS = 20_000
_TARGET_REGISTRY_COMMANDS = {
    "device": "config/device_registry/list",
    "area": "config/area_registry/list",
    "floor": "config/floor_registry/list",
    "label": "config/label_registry/list",
}


class _RegistryReads:
    """One read of each device, area, floor and label registry per build.

    HAMCP-619.  The effect-display admission and the target index both need
    these registries; whichever asks first issues the read under its own
    operation name and the other reuses the outcome, so a build sends each
    command at most once.  Each consumer validates the raw rows itself.  A
    failed read stays failed for the build; a cancelled one records nothing.
    """

    def __init__(self, request, websocket_client):
        self._request = request
        self._websocket_client = websocket_client
        self._outcomes: dict[str, tuple[bool, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def read(self, kind: str, operation: str) -> tuple[bool, Any]:
        """Return ``(True, rows)`` or ``(False, None)`` for ``kind``."""

        command = _TARGET_REGISTRY_COMMANDS[kind]
        async with self._locks.setdefault(kind, asyncio.Lock()):
            if kind not in self._outcomes:
                try:
                    value = await self._request(
                        operation,
                        lambda: self._websocket_client.command({"type": command}),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._outcomes[kind] = (False, None)
                else:
                    self._outcomes[kind] = (True, value)
        return self._outcomes[kind]


async def _collect_target_references(
    request,
    websocket_client,
    *,
    steps: list[TargetStep],
    gaps: dict[str, int],
    documents: dict[str, int],
    yaml_sources,
    entity_rows: list[Any],
    entity_registry_complete: bool,
    script_diagnostics=None,
    registry_reads: _RegistryReads | None = None,
) -> TargetReferences:
    """The device, area, floor and label targets with the registries they resolve by.

    HAMCP-619.  The four registries are read once per build, concurrently,
    and only when a step has a target to resolve; a build with no target
    step reads none (status ``not_read``).  A read that fails, is not a list,
    or returns more than ``MAX_TARGET_REGISTRY_ROWS`` rows is ``failed``,
    ``invalid`` or ``oversized`` and contributes no rows.  The membership and
    its index are built in a worker thread.  A YAML source whose read failed
    contributes nothing, as in ``_merged_service_references``; every origin
    counts against ``MAX_TARGET_STEPS``.  The script reader's steps keep
    origin ``script_reader``, so a query withholds them while that reader's
    authority is withdrawn.  ``registry_reads`` is the build's shared reader,
    so a registry the effect display already read is not read again.
    """

    if registry_reads is None:
        registry_reads = _RegistryReads(request, websocket_client)
    dropped = max(0, len(steps) - MAX_TARGET_STEPS)
    steps = list(steps[:MAX_TARGET_STEPS])
    gaps = dict(gaps)
    documents = dict(documents)
    reader = getattr(script_diagnostics, "target_references", None)
    if reader is not None:
        for code, count in reader.gaps.items():
            gaps[code] = gaps.get(code, 0) + count
        for item in reader.steps:
            if len(steps) >= MAX_TARGET_STEPS:
                dropped += 1
                continue
            steps.append(item)
        documents["script_reader"] = reader.documents.get("script_reader", 0)
    if yaml_sources is not None:
        failed = {
            source_type
            for source_type, row in (
                ("template", yaml_sources.template_coverage),
                ("script", yaml_sources.script_coverage),
            )
            if row.completeness == "unavailable"
        }
        for code, count in yaml_sources.target_gaps.items():
            gaps[code] = gaps.get(code, 0) + count
        for item in yaml_sources.target_steps:
            if item.source_type in failed:
                continue
            if len(steps) >= MAX_TARGET_STEPS:
                dropped += 1
                continue
            steps.append(item)
        documents["yaml_template"] = (
            0 if "template" in failed or yaml_sources.service_references is None
            else yaml_sources.service_references.documents.get("template", 0)
        )
        documents["yaml_script"] = 0 if "script" in failed else len(yaml_sources.script_ids)
    if dropped:
        gaps["target_reference_limit_exceeded"] = (
            gaps.get("target_reference_limit_exceeded", 0) + dropped
        )
    registries = {"entity": "read" if entity_registry_complete else "failed"}
    rows: dict[str, list[Any] | None] = {kind: None for kind in TARGET_KINDS}
    if any(item.selections for item in steps):

        async def read(kind: str):
            succeeded, value = await registry_reads.read(kind, f"target_{kind}_registry")
            if not succeeded:
                return kind, "failed", None
            if not isinstance(value, list):
                return kind, "invalid", None
            if len(value) > MAX_TARGET_REGISTRY_ROWS:
                return kind, "oversized", None
            return kind, "read", value

        for kind, status, value in await asyncio.gather(*(read(kind) for kind in TARGET_KINDS)):
            registries[kind] = status
            rows[kind] = value
    else:
        registries.update({kind: "not_read" for kind in TARGET_KINDS})

    def build() -> TargetReferences:
        membership = target_membership(
            entity_rows if entity_registry_complete else [],
            rows["device"], rows["area"], rows["floor"], rows["label"],
        )
        return build_target_references(
            steps, documents=documents, gaps=gaps, registries=registries,
            membership=membership,
        )

    return await run_bulk(build)


class DirectHaDependencyProvider(DependencySourceProvider):
    provider_id = "direct_ha_api"
    capabilities = frozenset(
        {
            ProviderCapability.DEPENDENCY_ANALYSIS,
            ProviderCapability.AUTOMATION_CONFIG,
            ProviderCapability.BLUEPRINT_SOURCE,
            ProviderCapability.ENTITY_REGISTRY_READ,
            ProviderCapability.CURRENT_ENTITY_STATE,
        }
    )

    def __init__(self, rest_client, websocket_client, *, secret: str = "", concurrency: int = 8, timeout: float = 60.0, script_reader_factory=None, dashboard_reader_factory=None, yaml_reader_factory=None, options_reader_factory=None):
        self.script_reader_factory = script_reader_factory
        # HAMCP-227: the reviewed dashboard reader; None reports dashboards unavailable.
        self.dashboard_reader_factory = dashboard_reader_factory
        # HAMCP-264: the reviewed YAML reader captured for the dependency_index
        # purpose; None reports YAML templates and scripts unavailable.
        self.yaml_reader_factory = yaml_reader_factory
        # HAMCP-580: the stored config-entry options read for UI template
        # helpers; None counts each helper not read (today's behaviour).
        self.options_reader_factory = options_reader_factory
        self.rest_client = rest_client
        self.websocket_client = websocket_client
        self.secret = secret
        self.concurrency = max(1, min(concurrency, 10))
        self.timeout = max(1.0, min(timeout, 120.0))
        self._pending_writes: dict[str, int] = {}
        self._pending_write_sequence = 0
        self._pending_write_overflow = False
        self._pending_write_overflow_count = 0
        self._pending_script_writes: dict[str, int] = {}
        self._pending_script_write_sequence = 0
        self._pending_script_write_overflow = False
        self._pending_script_write_overflow_count = 0

    def note_automation_write(self, automation_id: Any) -> None:
        """Record a governed write so loaded config is verified until reloaded.

        Home Assistant reloads the automation after the write response, so the
        loaded configuration may briefly predate the write. The stored read is
        used for a journaled automation until loaded and stored agree.

        Storage is bounded. A write beyond the bound sets an overflow flag
        that no build clears: its identity is unknown, so no build can show
        that it was reloaded. Every build is partial while the flag is set.
        """

        key = str(automation_id)
        self._pending_write_sequence += 1
        if key in self._pending_writes or len(self._pending_writes) < MAX_PENDING_AUTOMATION_WRITES:
            self._pending_writes[key] = self._pending_write_sequence
        else:
            self._pending_write_overflow = True
            self._pending_write_overflow_count += 1

    def note_script_write(self, script_id: Any) -> None:
        """HAMCP-212: journal a governed script write until its reload is verified.

        Home Assistant reloads scripts after the write response, so the loaded
        configuration may briefly predate the write. Same bounds and sticky
        overflow as note_automation_write.
        """

        key = str(script_id)
        self._pending_script_write_sequence += 1
        if key in self._pending_script_writes or len(self._pending_script_writes) < MAX_PENDING_SCRIPT_WRITES:
            self._pending_script_writes[key] = self._pending_script_write_sequence
        else:
            self._pending_script_write_overflow = True
            self._pending_script_write_overflow_count += 1

    def _settle_pending_script_writes(
        self, snapshot: dict[str, int], verified: set[str],
    ) -> None:
        for key in verified:
            if key in snapshot and self._pending_script_writes.get(key) == snapshot[key]:
                del self._pending_script_writes[key]

    def _settle_pending_writes(
        self, snapshot: dict[str, int], verified: set[str],
    ) -> None:
        """Clear only entries verified by this build and not rewritten since.

        The overflow flag is never cleared here; see note_automation_write.
        """

        for key in verified:
            if key in snapshot and self._pending_writes.get(key) == snapshot[key]:
                del self._pending_writes[key]

    @property
    def available(self) -> bool:
        return True

    async def fetch(self, request: EvidenceRequest) -> ProviderResult:
        started = time.perf_counter()
        scan = await self.scan()
        completeness = ProviderCompleteness.COMPLETE
        if any(item.completeness == "partial" for item in scan.coverage):
            completeness = ProviderCompleteness.PARTIAL
        if all(item.completeness in {"unavailable", "unsupported"} for item in scan.coverage):
            completeness = ProviderCompleteness.UNAVAILABLE
        references = [
            EvidenceReference(item.evidence_id, self.provider_id, item.relation, item.evidence_summary)
            for item in scan.findings[: max(1, min(request.max_evidence, 100))]
        ]
        return ProviderResult(
            provider_id=self.provider_id,
            capability=request.capability,
            completeness=completeness,
            evidence=references,
            warnings=[warning for item in scan.coverage for warning in item.warnings][:20],
            timing_ms=(time.perf_counter() - started) * 1000,
            coverage=ProviderCoverage(len(scan.coverage), sum(item.completeness == "complete" for item in scan.coverage)),
        )

    async def scan(self) -> DependencyScanResult:
        """Read every source; the dashboard phase runs last and never outlives the scan."""
        from .script_sources import create_script_reader

        return await self._scan_sources(create_script_reader(self.dashboard_reader_factory))

    async def _scan_sources(self, dashboard_reader) -> DependencyScanResult:
        # Import after the dependency package is initialized; governance uses
        # this shared index at runtime and a module-level import would create a
        # package initialization cycle.
        from ..governance.risk import (
            automation_action_consequence_profile,
            effect_digest_key,
            withheld_effect_digest_key,
        )
        from .authority import current_semantic_evidence

        # Capture before reading; never mint replacement authority mid-scan.
        semantic_evidence = current_semantic_evidence()

        scan_started = time.perf_counter()
        findings = []
        dynamic = []
        obligations = []
        automation_action_profiles: list[
            AutomationActionRiskProfile
        ] = []
        automation_read_failures: list[AutomationReadFailure] = []
        metadata: dict[str, dict[str, Any]] = {}
        label_memberships: dict[str, tuple[str, ...]] = {}
        label_membership_fingerprints: dict[str, str] = {}
        label_membership_complete: dict[str, bool] = {}
        label_selector_authority: dict[
            str, LabelSelectorAuthorityEvidence
        ] = {}
        label_lookup_resolutions: dict[
            str, tuple[str, str | None]
        ] = {}
        label_membership_truncated: tuple[str, ...] = ()
        label_registry_complete = False
        coverage: list[SourceCoverageItem] = []
        request_counts: Counter[str] = Counter()
        request_time_ms: dict[str, float] = defaultdict(float)
        queue_wait_samples_ms: list[float] = []
        active_requests = 0
        maximum_concurrency = 0
        semaphore = asyncio.Semaphore(self.concurrency)

        async def request(operation: str, factory, *, queued: bool = False):
            nonlocal active_requests, maximum_concurrency
            queued_at = time.perf_counter()
            if queued:
                await semaphore.acquire()
                queue_wait_samples_ms.append((time.perf_counter() - queued_at) * 1000)
            started = time.perf_counter()
            request_counts[operation] += 1
            active_requests += 1
            maximum_concurrency = max(maximum_concurrency, active_requests)
            try:
                return await asyncio.wait_for(factory(), self.timeout)
            finally:
                active_requests -= 1
                request_time_ms[operation] += (time.perf_counter() - started) * 1000
                if queued:
                    semaphore.release()

        # B39-136-R3b: the reviewed template semantics are only valid for a
        # supported Home Assistant release, so the running version is read as
        # part of this scan.  Binding it to the scan means the R2 source-read
        # fence already governs its freshness: a fenced post-lock refresh
        # cannot be satisfied by a scan that observed an older version.
        home_assistant_version: str | None = None
        home_assistant_version_status = "unavailable"
        try:
            config = await request(
                "home_assistant_config",
                lambda: self.rest_client.request("GET", rest_path("/config")),
            )
            if not isinstance(config, dict):
                home_assistant_version_status = "unreadable"
            else:
                observed = config.get("version")
                if isinstance(observed, str) and observed.strip():
                    home_assistant_version = observed.strip()[:64]
                    home_assistant_version_status = "observed"
                else:
                    home_assistant_version_status = "unreadable"
        except Exception:
            # Connectivity failure, timeout, or transport error.  Fails closed
            # downstream; it is never treated as an admitted version.
            home_assistant_version_status = "unavailable"

        state_started = time.perf_counter()
        try:
            states = await request("states_inventory", lambda: self.rest_client.request("GET", rest_path("/states")))
            if not isinstance(states, list):
                raise TypeError("state response is not a list")
            METRICS.record_provider_result(self.provider_id, "complete", dispatched=True)
        except Exception:
            METRICS.record_provider_result(self.provider_id, "failed", dispatched=True)
            raise

        registry = []
        registry_warning = []
        entity_registry_complete = False
        try:
            registry = await request(
                "entity_registry_inventory",
                lambda: self.websocket_client.command({"type": "config/entity_registry/list"}),
            )
            if not isinstance(registry, list):
                registry = []
                registry_warning.append("Entity registry returned an invalid response.")
            else:
                entity_registry_complete = True
            METRICS.record_provider_result(
                self.provider_id,
                "complete" if not registry_warning else "partial",
                dispatched=True,
            )
        except Exception:
            registry_warning.append("Entity registry could not be read; target metadata is partial.")
            METRICS.record_provider_result(self.provider_id, "failed", dispatched=True)

        semantic_registry = await _deduplicate_identical_entity_registry_records_sliced(
            registry
        )

        expand_snapshot_evidence = _build_expand_snapshot_evidence(
            states=states,
            entity_registry=semantic_registry,
            entity_registry_complete=entity_registry_complete,
        )

        # HAMCP-852: a row that is not an object has nothing to read; the
        # snapshot evidence above has already counted it.
        states = [state for state in states if isinstance(state, dict)]
        for state in states:
            entity_id = str(state.get("entity_id", "")).lower()
            if not entity_id:
                continue
            attrs = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
            metadata[entity_id] = {
                "entity_id": entity_id,
                "entity_exists": True,
                "registry_entry_exists": False,
                "domain": entity_id.split(".", 1)[0],
                # HAMCP-226: screened whole on the original before redaction.
                "friendly_name": (
                    screen(attrs["friendly_name"], (self.secret,) if self.secret else ())
                    if isinstance(attrs.get("friendly_name"), str) else None
                ) or redact_data(attrs.get("friendly_name"), secret=self.secret, max_string=160),
                # HAMCP-226 review 1 (H1): likewise, before the 128-character cut.
                "state": (
                    screen(state["state"], (self.secret,) if self.secret else ())
                    if isinstance(state.get("state"), str) else None
                ) or redact_data(state.get("state"), secret=self.secret, max_string=128),
                # HAMCP-226: evidence for ``target_availability``; the service
                # keeps it only as an ISO 8601 timestamp.
                "last_changed": str(state.get("last_changed") or "")[:64],
            }
        for entry in semantic_registry:
            if not isinstance(entry, dict):
                continue
            entity_id = str(entry.get("entity_id", "")).lower()
            if not entity_id:
                continue
            item = metadata.setdefault(
                entity_id,
                {"entity_id": entity_id, "entity_exists": False, "domain": entity_id.split(".", 1)[0]},
            )
            item.update(
                {
                    "registry_entry_exists": True,
                    "platform": entry.get("platform"),
                    "device_id": entry.get("device_id"),
                    "area_id": entry.get("area_id"),
                    "disabled": bool(entry.get("disabled_by")),
                    "hidden": bool(entry.get("hidden_by")),
                }
            )

        automations = sorted(
            (
                state
                for state in states
                if str(state.get("entity_id", "")).startswith(
                    "automation."
                )
            ),
            key=lambda state: str(state.get("entity_id", "")),
        )
        automation_inventory_overflow = automations[
            MAX_AUTOMATION_SOURCES:
        ]
        automations = automations[:MAX_AUTOMATION_SOURCES]
        automation_inventory_overflow_count = len(
            automation_inventory_overflow
        )
        if automation_inventory_overflow_count:
            overflow_identities = sorted(
                str(state.get("entity_id", ""))[:128]
                for state in automation_inventory_overflow
            )
            overflow_fingerprint = hashlib.sha256(
                json.dumps(
                    overflow_identities,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            obligations.append(
                make_coverage_failure_obligation(
                    source_type="automation",
                    source_id="dependency_provider",
                    source_entity_id=None,
                    config_path="$",
                    relation="other_structured_reference",
                    reason_code="automation_inventory_limit_exceeded",
                    configuration_fingerprint=overflow_fingerprint,
                    limit_exceeded=True,
                )
            )
        # HAMCP-209 (D3/D4): read each automation's LOADED configuration over
        # one pipelined WebSocket connection instead of one serialized REST
        # read (lock + full automations.yaml parse) per automation. The stored
        # REST read remains only for the reported cases in LOADED_FALLBACK_REASONS.
        pending_snapshot = dict(self._pending_writes)
        journal_overflow = self._pending_write_overflow
        journal_overflow_count = self._pending_write_overflow_count
        source_counts: Counter[str] = Counter()
        fallback_reasons: Counter[str] = Counter()
        verified_pending: set[str] = set()
        unverified_loaded: set[str] = set()
        loaded: dict[str, tuple[Any, Any]] = {}
        loaded_source_failure: str | None = None
        loaded_command_count = 0
        loaded_connection_count = 0
        loaded_entities = []
        # HAMCP-212: script configurations ride the same batch. Identity comes
        # from the registry before any read; the reader is created once here.
        from .script_sources import (
            LoadedScriptSource, create_script_reader, select_script_candidates,
        )
        script_pending_snapshot = dict(self._pending_script_writes)
        script_journal_overflow = self._pending_script_write_overflow
        script_journal_overflow_count = self._pending_script_write_overflow_count
        script_selection = None
        script_reader = None
        script_entities: list[str] = []
        loaded_scripts: dict[str, tuple[Any, Any]] = {}
        if self.script_reader_factory is not None:
            script_selection = select_script_candidates(
                states, registry, registry_complete=entity_registry_complete, secret=self.secret,
            )
            script_reader = create_script_reader(self.script_reader_factory)
            if script_reader is not None:
                script_states = {
                    state.get("entity_id"): state for state in states if isinstance(state, dict)
                }
                for entity_id, _key in script_selection.candidates:
                    state = script_states.get(entity_id)
                    if (
                        state is not None
                        and state.get("state") != "unavailable"
                        and batch_command_allowed({"type": "script/config", "entity_id": entity_id})
                    ):
                        script_entities.append(entity_id)
        for state in automations:
            attrs = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
            entity_id = state.get("entity_id")
            if (
                attrs.get("id")
                and state.get("state") != "unavailable"
                and batch_command_allowed({"type": "automation/config", "entity_id": entity_id})
            ):
                loaded_entities.append(entity_id)
        command_batch = getattr(self.websocket_client, "command_batch", None)
        if not callable(command_batch):
            loaded_source_failure = "loaded_source_unsupported"
        elif loaded_entities or script_entities:
            payloads = []
            for entity_id in loaded_entities:
                payloads.append({"type": "automation/config", "entity_id": entity_id})
                payloads.append(
                    {"type": "search/related", "item_type": "automation", "item_id": entity_id}
                )
            for entity_id in script_entities:
                payloads.append({"type": "script/config", "entity_id": entity_id})
                payloads.append(
                    {"type": "search/related", "item_type": "script", "item_id": entity_id}
                )
            loaded_command_count = len(payloads)
            loaded_connection_count = 1
            try:
                outcomes = await request(
                    "loaded_config_batch",
                    lambda: command_batch(payloads),
                )
                if not isinstance(outcomes, list) or len(outcomes) != len(payloads):
                    raise TypeError("loaded configuration batch is incomplete")
                for index, entity_id in enumerate(loaded_entities):
                    loaded[entity_id] = (outcomes[2 * index], outcomes[2 * index + 1])
                offset = 2 * len(loaded_entities)
                for index, entity_id in enumerate(script_entities):
                    loaded_scripts[entity_id] = (
                        outcomes[offset + 2 * index], outcomes[offset + 2 * index + 1],
                    )
            except Exception:
                loaded.clear()
                loaded_scripts.clear()
                loaded_source_failure = "loaded_source_unavailable"
        loaded_script_source = LoadedScriptSource(
            outcomes=loaded_scripts,
            available=frozenset(script_entities),
            failure=loaded_source_failure,
            pending=script_pending_snapshot,
            overflow=script_journal_overflow,
        )

        def loaded_route(state, internal_id) -> tuple[dict[str, Any] | None, str | None]:
            """Return the loaded config, or the reported reason to read stored."""

            if state.get("state") == "unavailable":
                return None, "loaded_entity_unavailable"
            if loaded_source_failure is not None:
                return None, loaded_source_failure
            outcome = loaded.get(state.get("entity_id"))
            if outcome is None:
                return None, "loaded_config_unreadable"
            (config_ok, config_result), (search_ok, search_result) = outcome
            if (
                not config_ok
                or not isinstance(config_result, dict)
                or not isinstance(config_result.get("config"), dict)
                or not search_ok
                or not isinstance(search_result, dict)
            ):
                return None, "loaded_config_unreadable"
            config = config_result["config"]
            blueprints = search_result.get("automation_blueprint", [])
            if not isinstance(blueprints, list):
                return None, "loaded_config_unreadable"
            if blueprints or "use_blueprint" in config:
                return None, "blueprint_instance"
            if str(config.get("id")) != str(internal_id):
                return None, "loaded_identity_mismatch"
            return config, None

        async def fetch_stored(internal_id):
            try:
                config = await request(
                    "automation_config",
                    lambda: self.rest_client.request(
                        "GET", rest_path("/config/automation/config/{}", internal_id)
                    ),
                    queued=True,
                )
                if not isinstance(config, dict):
                    return None, "automation_config_invalid"
                return config, None
            except Exception:
                return None, "automation_config_unreadable"

        async def fetch_automation(state):
            attrs = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
            internal_id = attrs.get("id")
            if not internal_id:
                return state, None, "automation_id_missing"
            journal_key = str(internal_id)
            tracked = journal_key in pending_snapshot
            config, reason = loaded_route(state, internal_id)
            if reason is None and not (tracked or journal_overflow):
                source_counts["loaded_websocket"] += 1
                return state, config, None
            stored, failure = await fetch_stored(internal_id)
            if reason is None:
                # A governed write is pending: the reload may not have run yet.
                if failure is None and _canonical(stored) == _canonical(config):
                    verified_pending.add(journal_key)
                    source_counts["loaded_websocket"] += 1
                    return state, config, None
                if failure is not None and not tracked:
                    # Only the journal overflow routed this automation here
                    # (a package automation has no stored form). The loaded
                    # configuration stands; the overflow keeps the build
                    # partial as pending_write_unreconciled.
                    source_counts["loaded_websocket"] += 1
                    return state, config, None
                reason = "pending_write_reload"
            elif failure is None and reason in _STABLE_LOADED_REASONS:
                # The stale loaded entity routes here until its reload lands,
                # after which loaded == stored; the stored read is exact now.
                verified_pending.add(journal_key)
            elif failure is None and reason in _UNVERIFIED_LOADED_REASONS:
                unverified_loaded.add(id(state))
            fallback_reasons[reason] += 1
            source_counts["stored_rest"] += 1
            return state, stored, failure

        auto_started = time.perf_counter()
        results = await asyncio.gather(*(fetch_automation(state) for state in automations))

        # A journaled write whose automation is absent from the loaded
        # inventory was either deleted (stored 404) or is not loaded yet.
        inventory_ids = {
            str(state.get("attributes", {}).get("id"))
            for state in [*automations, *automation_inventory_overflow]
            if isinstance(state.get("attributes"), dict) and state["attributes"].get("id")
        }
        pending_not_loaded = 0
        for key in sorted(set(pending_snapshot) - inventory_ids):
            try:
                stored = await request(
                    "automation_config",
                    lambda key=key: self.rest_client.request(
                        "GET", rest_path("/config/automation/config/{}", key),
                        expected_statuses=frozenset({404}),
                    ),
                    queued=True,
                )
            except Exception:
                stored = None
            if isinstance(stored, ExpectedHttpStatus) and stored.status == 404:
                verified_pending.add(key)
                continue
            pending_not_loaded += 1
            bounded_key = _bounded_provider_identity(key, secret=self.secret)
            automation_read_failures.append(
                AutomationReadFailure(
                    source_id=bounded_key,
                    source_entity_id=None,
                    reason_code=PENDING_WRITE_UNRECONCILED,
                )
            )
            obligations.append(
                make_coverage_failure_obligation(
                    source_type="automation",
                    source_id=bounded_key,
                    source_entity_id=None,
                    config_path="$",
                    relation="other_structured_reference",
                    reason_code=PENDING_WRITE_UNRECONCILED,
                )
            )
        if journal_overflow:
            # Identities beyond the journal cap are unknown; a written
            # automation that is not loaded yet cannot be ruled out by any
            # build, so this obligation recurs until the provider restarts.
            obligations.append(
                make_coverage_failure_obligation(
                    source_type="automation",
                    source_id="dependency_provider_pending_writes",
                    source_entity_id=None,
                    config_path="$",
                    relation="other_structured_reference",
                    reason_code=PENDING_WRITE_UNRECONCILED,
                )
            )
        self._settle_pending_writes(pending_snapshot, verified_pending)
        unreconciled_writes = pending_not_loaded

        # HAMCP-542: one keyed-digest key per scan, from the installation secret.
        digest_key = effect_digest_key(self.secret)
        profile_inputs: list[tuple[str, str | None, Any, dict[str, Any]]] = []
        state_trigger_values: list[Any] = []
        failed = 0
        automation_call_documents = []
        # HAMCP-579: service names, kept beside (not inside) the findings.
        service_refs: list[ServiceReference] = []
        service_gaps: dict[str, int] = {}
        service_documents = {"automation": 0}
        # HAMCP-619: device, area, floor and label targets, beside them too.
        target_steps: list[TargetStep] = []
        target_gaps: dict[str, int] = {}
        target_documents = {"automation": 0}
        blueprint_failures = 0
        parse_started = time.perf_counter()
        for state, config, failure in results:
            # HAMCP-805 (E3): each automation is extracted in its own slice.
            await yield_to_due_work()
            attrs = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
            internal_id = _bounded_provider_identity(
                attrs.get("id") or state.get("entity_id"),
                secret=self.secret,
            )
            source_entity_id = _bounded_provider_identity(
                state.get("entity_id"),
                secret=self.secret,
            )
            if failure or config is None:
                failed += 1
                failure_reason = str(
                    failure or "automation_config_unreadable"
                )
                automation_read_failures.append(
                    AutomationReadFailure(
                        source_id=internal_id,
                        source_entity_id=source_entity_id,
                        reason_code=failure_reason,
                    )
                )
                obligations.append(
                    make_coverage_failure_obligation(
                        source_type="automation",
                        source_id=internal_id,
                        source_entity_id=source_entity_id,
                        config_path="$",
                        relation="other_structured_reference",
                        reason_code=failure_reason,
                    )
                )
                if str(attrs.get("id")) in pending_snapshot:
                    # A journaled write whose configuration could not be
                    # read stays pending and unreconciled.
                    unreconciled_writes += 1
                    obligations.append(
                        make_coverage_failure_obligation(
                            source_type="automation",
                            source_id=internal_id,
                            source_entity_id=source_entity_id,
                            config_path="$",
                            relation="other_structured_reference",
                            reason_code=PENDING_WRITE_UNRECONCILED,
                        )
                    )
                continue
            if id(state) in unverified_loaded:
                # The stored read stands in for loaded configuration that
                # could not be read; what is running is unverified.
                obligations.append(
                    make_coverage_failure_obligation(
                        source_type="automation",
                        source_id=internal_id,
                        source_entity_id=source_entity_id,
                        config_path="$",
                        relation="other_structured_reference",
                        reason_code=LOADED_CONFIG_UNAVAILABLE,
                    )
                )
            automation_call_documents.append((internal_id, source_entity_id, config))
            blueprint = config.get("use_blueprint")
            parsed_blueprint = None
            blueprint_read_failure = None
            if isinstance(blueprint, dict):
                path = blueprint.get("path")
                parsed_blueprint, blueprint_read_failure = (
                    _read_blueprint_with_status(path)
                    if isinstance(path, str)
                    else (None, "blueprint_source_unavailable")
                )
            extracted, unresolved, extracted_obligations = (
                extract_document_with_obligations(
                    source_type="automation",
                    source_id=internal_id,
                    source_entity_id=source_entity_id,
                    source_name=attrs.get("friendly_name"),
                    source_state=state.get("state"),
                    config=config,
                    secret=self.secret,
                )
            )
            action_config = config
            if isinstance(blueprint, dict):
                if parsed_blueprint is None:
                    blueprint_failures += 1
                    obligations.append(
                        make_coverage_failure_obligation(
                            source_type="blueprint",
                            source_id=internal_id,
                            source_entity_id=source_entity_id,
                            config_path="$.use_blueprint.path",
                            relation="blueprint_resolved_role",
                            reason_code=(
                                blueprint_read_failure
                                or "blueprint_source_unavailable"
                            ),
                            configuration_fingerprint=(
                                extracted_obligations[0].configuration_fingerprint
                                if extracted_obligations
                                else None
                            ),
                        )
                    )
                    action_config = {
                        "action": [
                            {"service": "{{ unresolved_blueprint_action }}"}
                        ]
                    }
                else:
                    resolved_blueprint, blueprint_resolution_complete = (
                        _resolve_blueprint_inputs(parsed_blueprint, config)
                    )
                    if not blueprint_resolution_complete:
                        blueprint_failures += 1
                        obligations.append(
                            make_coverage_failure_obligation(
                                source_type="blueprint",
                                source_id=internal_id,
                                source_entity_id=source_entity_id,
                                config_path="$.use_blueprint.input",
                                relation="blueprint_resolved_role",
                                reason_code=(
                                    "blueprint_input_resolution_limit_exceeded"
                                ),
                                configuration_fingerprint=(
                                    extracted_obligations[0].configuration_fingerprint
                                    if extracted_obligations
                                    else None
                                ),
                                limit_exceeded=True,
                            )
                        )
                    findings.extend(
                        resolve_blueprint_roles(
                            extracted,
                            parsed_blueprint,
                            source_id=internal_id,
                        )
                    )
                    if blueprint_resolution_complete:
                        (
                            extracted_obligations,
                            blueprint_findings,
                            blueprint_dynamic,
                            blueprint_obligations,
                            discharged_dynamic_ids,
                        ) = discharge_resolved_blueprint_source_obligation(
                            automation_config=config,
                            resolved_blueprint_config=resolved_blueprint,
                            raw_obligations=extracted_obligations,
                            source_id=internal_id,
                            source_entity_id=source_entity_id,
                            source_name=attrs.get("friendly_name"),
                            source_state=state.get("state"),
                            secret=self.secret,
                        )
                        unresolved = [
                            item
                            for item in unresolved
                            if item.evidence_id
                            not in discharged_dynamic_ids
                        ]
                    else:
                        (
                            blueprint_findings,
                            blueprint_dynamic,
                            blueprint_obligations,
                        ) = extract_document_with_obligations(
                            source_type="blueprint",
                            source_id=internal_id,
                            source_entity_id=source_entity_id,
                            source_name=attrs.get("friendly_name"),
                            source_state=state.get("state"),
                            config=resolved_blueprint,
                            secret=self.secret,
                        )
                    findings.extend(blueprint_findings)
                    dynamic.extend(blueprint_dynamic)
                    obligations.extend(blueprint_obligations)
                    action_config = resolved_blueprint
            findings.extend(extracted)
            dynamic.extend(unresolved)
            obligations.extend(extracted_obligations)
            state_trigger_values.extend(
                extract_state_trigger_values(
                    action_config,
                    source_id=internal_id,
                    source_entity_id=source_entity_id,
                    secret=self.secret,
                    source_state=state.get("state"),
                )
            )
            if isinstance(action_config, dict):
                refs, gaps = extract_service_references(
                    action_config, source_type="automation",
                    source_id=internal_id, source_entity_id=source_entity_id,
                )
                room = MAX_SERVICE_REFERENCES - len(service_refs)
                service_refs.extend(refs[:room])
                if len(refs) > room:
                    service_gaps["service_reference_limit_exceeded"] = (
                        service_gaps.get("service_reference_limit_exceeded", 0) + len(refs) - room
                    )
                service_documents["automation"] += 1
                for code, count in gaps.items():
                    service_gaps[code] = service_gaps.get(code, 0) + count
                steps, step_gaps = extract_target_steps(
                    action_config, source_type="automation",
                    source_id=internal_id, source_entity_id=source_entity_id,
                    source_name=attrs.get("friendly_name"),
                )
                target_steps.extend(steps)
                target_documents["automation"] += 1
                for code, count in step_gaps.items():
                    target_gaps[code] = target_gaps.get(code, 0) + count
            consequence = automation_action_consequence_profile(
                action_config, digest_key=digest_key
            )
            profile_inputs.append(
                (internal_id, source_entity_id, action_config, consequence)
            )

        # HAMCP-619: the effect display and the target index share one read
        # of each device, area, floor and label registry per build.
        registry_reads = _RegistryReads(request, self.websocket_client)
        # HAMCP-209 (H1): displayed effect values are admitted by registry
        # membership, read once per build and only when a profile exists.
        effect_display_registry = None
        effect_display_unverified = 0
        if profile_inputs:
            effect_display_registry = await _read_effect_display_registry(
                request,
                self.rest_client,
                self.websocket_client,
                metadata=metadata,
                entity_registry=semantic_registry,
                entity_registry_complete=entity_registry_complete,
                effect_targets=(
                    str(token)
                    for *_, consequence in profile_inputs
                    for token in consequence["effect_targets"]
                ),
                registry_reads=registry_reads,
            )
        # HAMCP-542: a field withheld by its service schema must be bound
        # under the withheld key too, which needs the registry read above.
        # Targets do not depend on it, so the registry read is unchanged.
        withheld_field = _schema_withheld_field(effect_display_registry)
        profile_inputs = [
            (
                internal_id,
                source_entity_id,
                action_config,
                automation_action_consequence_profile(
                    action_config,
                    digest_key=digest_key,
                    withheld_field=withheld_field,
                )
                if _has_schema_withheld_field(action_config, withheld_field)
                else consequence,
            )
            for internal_id, source_entity_id, action_config, consequence in (
                profile_inputs
            )
        ]
        for internal_id, source_entity_id, action_config, consequence in profile_inputs:
            effect_display = _EffectDisplayFilter(
                action_config,
                secret=self.secret,
                registry=effect_display_registry,
                digest_key=digest_key,
                withheld_digest_key=withheld_effect_digest_key(),
            )
            displayed_domains = tuple(
                effect_display.domain(str(item))
                for item in consequence["action_domains"]
            )
            displayed_services = tuple(
                effect_display.service(str(item))
                for item in consequence["services"]
            )
            displayed_targets = tuple(
                effect_display.target(str(item))
                for item in consequence["effect_targets"]
            )
            displayed_data = tuple(
                effect_display.data(str(item))
                for item in consequence["effect_data"]
            )
            effect_display_unverified += effect_display.unverified
            automation_action_profiles.append(
                AutomationActionRiskProfile(
                    source_id=internal_id,
                    source_entity_id=source_entity_id,
                    risk_level=str(consequence["risk_level"]),
                    physical_consequence=str(
                        consequence["physical_consequence"]
                    ),
                    complete=bool(consequence["complete"]),
                    truncated=bool(consequence["truncated"]),
                    action_domains=displayed_domains,
                    services=displayed_services,
                    reason_codes=tuple(
                        str(item)
                        for item in consequence["reason_codes"]
                    ),
                    effect_projection_model=str(
                        consequence["effect_projection_model"]
                    ),
                    effect_targets=displayed_targets,
                    effect_data=displayed_data,
                    effect_structure_fingerprint=str(
                        consequence["effect_structure_fingerprint"]
                    ),
                    effect_projection_fingerprint=str(
                        consequence["effect_projection_fingerprint"]
                    ),
                    effect_projection_clipped=bool(
                        consequence["effect_projection_clipped"]
                    ),
                    evidence_fingerprint=str(
                        consequence["evidence_fingerprint"]
                    ),
                    analysis_complete=bool(
                        consequence["analysis_complete"]
                    ),
                    semantic_complete=bool(
                        consequence["semantic_complete"]
                    ),
                    # A value digested only because its registry was
                    # unavailable makes the display partial.
                    presentation_truncated=(
                        bool(consequence["presentation_truncated"])
                        or effect_display.unverified
                    ),
                    processing_limit_exceeded=bool(
                        consequence["processing_limit_exceeded"]
                    ),
                    processing_limit_reason=(
                        str(consequence["processing_limit_reason"])
                        if consequence["processing_limit_reason"] is not None
                        else None
                    ),
                    processing_observed_action_step_count=int(
                        consequence[
                            "processing_observed_action_step_count"
                        ]
                    ),
                    processing_action_step_limit=int(
                        consequence["processing_action_step_limit"]
                    ),
                    processing_action_depth_limit=int(
                        consequence["processing_action_depth_limit"]
                    ),
                    processing_observed_effect_node_count=int(
                        consequence[
                            "processing_observed_effect_node_count"
                        ]
                    ),
                    processing_effect_node_limit=int(
                        consequence["processing_effect_node_limit"]
                    ),
                    processing_effect_depth_limit=int(
                        consequence["processing_effect_depth_limit"]
                    ),
                    processing_overflow_fingerprint=(
                        str(consequence["processing_overflow_fingerprint"])
                        if consequence["processing_overflow_fingerprint"]
                        is not None
                        else None
                    ),
                    action_domain_count=int(
                        consequence["action_domain_count"]
                    ),
                    action_domains_fingerprint=str(
                        consequence["action_domains_fingerprint"]
                    ),
                    service_count=int(consequence["service_count"]),
                    services_fingerprint=str(
                        consequence["services_fingerprint"]
                    ),
                    reason_code_count=int(
                        consequence["reason_code_count"]
                    ),
                    reason_codes_fingerprint=str(
                        consequence["reason_codes_fingerprint"]
                    ),
                    effect_target_count=int(
                        consequence["effect_target_count"]
                    ),
                    effect_targets_fingerprint=str(
                        consequence["effect_targets_fingerprint"]
                    ),
                    effect_data_count=int(
                        consequence["effect_data_count"]
                    ),
                    effect_data_fingerprint=str(
                        consequence["effect_data_fingerprint"]
                    ),
                )
            )

        literal_label_selectors = sorted(
            {
                selector
                for item in obligations
                if "entity_set_producer:label_entities"
                in item.context_provenance
                for selector in item.literal_selectors
            },
            key=lambda item: item.encode("utf-8"),
        )
        label_warning: list[str] = []
        if literal_label_selectors:
            selector_inventory_complete = True
            if len(literal_label_selectors) > MAX_LITERAL_LABEL_SELECTORS:
                selector_inventory_complete = False
                literal_label_selectors = literal_label_selectors[
                    :MAX_LITERAL_LABEL_SELECTORS
                ]
                label_warning.append(
                    "Literal label selectors exceeded the bounded dependency payload."
                )
            label_registry: list[Any] = []
            label_inventory_available = False
            label_inventory_raw_bound_exceeded = False
            try:
                label_registry = await request(
                    "label_registry_inventory",
                    lambda: self.websocket_client.command(
                        {"type": "config/label_registry/list"}
                    ),
                )
                if not isinstance(label_registry, list):
                    label_registry = []
                    label_warning.append(
                        "Label registry returned an invalid response."
                    )
                elif len(label_registry) > MAX_LABEL_REGISTRY_ENTRIES:
                    label_inventory_raw_bound_exceeded = True
                    label_registry = sorted(
                        label_registry,
                        key=lambda item: json.dumps(
                            item, sort_keys=True, default=str
                        ),
                    )[:MAX_LABEL_REGISTRY_ENTRIES]
                    label_warning.append(
                        "Label registry exceeded the bounded dependency payload."
                    )
                else:
                    label_inventory_available = True
            except Exception:
                label_warning.append(
                    "Label registry could not be read for dynamic dependency resolution."
                )
            label_evidence = _build_label_membership_evidence(
                literal_label_selectors,
                entity_registry=registry,
                label_registry=label_registry,
                entity_inventory_available=entity_registry_complete,
                label_inventory_available=label_inventory_available,
                selector_inventory_complete=selector_inventory_complete,
                label_inventory_raw_bound_exceeded=(
                    label_inventory_raw_bound_exceeded
                ),
            )
            (
                label_memberships,
                label_membership_fingerprints,
                label_membership_truncated,
                label_lookup_resolutions,
                membership_complete,
            ) = label_evidence
            label_membership_complete = dict(
                label_evidence.selector_complete
            )
            label_selector_authority = dict(
                label_evidence.selector_authority
            )
            label_registry_complete = bool(
                membership_complete
                and not registry_warning
                and not label_warning
            )
            registry_warning.extend(label_warning)

        obligations = resolve_literal_label_obligations(
            obligations,
            label_memberships=label_memberships,
            label_membership_fingerprints=(
                label_membership_fingerprints
            ),
            label_membership_truncated=label_membership_truncated,
            label_lookup_resolutions=label_lookup_resolutions,
            label_registry_complete=label_registry_complete,
            label_membership_complete=label_membership_complete,
            expand_snapshot_evidence=expand_snapshot_evidence,
        )
        # Compatibility findings are a projection of the same post-registry
        # ledger consumed by helper risk and persisted in the index.  Retain
        # structured/blueprint-role findings, replace pre-resolution template
        # projections, and never leave a stale opaque label projection behind.
        ledger_findings, ledger_dynamic = project_obligations(
            obligations,
            secret=self.secret,
        )
        findings = [
            item
            for item in findings
            if item.match_type != "template_ast_exact"
        ]
        findings.extend(ledger_findings)
        dynamic = ledger_dynamic

        # HAMCP-209: the index records which configuration source it used.
        if source_counts["loaded_websocket"] and source_counts["stored_rest"]:
            automation_config_source = "mixed"
        elif source_counts["stored_rest"]:
            automation_config_source = STORED_AUTOMATION_SOURCE
        elif source_counts["loaded_websocket"]:
            automation_config_source = LOADED_AUTOMATION_SOURCE
        else:
            automation_config_source = "none"
        automation_source_policy = (
            f"automation_config_source={automation_config_source}; "
            f"loaded={source_counts['loaded_websocket']}; "
            f"stored={source_counts['stored_rest']}; "
            "stored fallback reasons: "
            + (", ".join(f"{key}={count}" for key, count in sorted(fallback_reasons.items())) or "none")
        )
        automation_coverage_failure_sources = {
            item.source_id
            for item in obligations
            if item.source_type == "automation"
            and item.outcome == "coverage_failure"
        }
        automation_failed_items = max(
            failed + automation_inventory_overflow_count,
            len(automation_coverage_failure_sources),
        )
        automation_partial_reasons = sorted({
            item.reason_code
            for item in obligations
            if item.source_type == "automation"
            and item.outcome == "coverage_failure"
            and item.reason_code
        })
        automation_status = (
            "complete"
            if automation_failed_items == 0
            else "partial"
            if results or pending_not_loaded or journal_overflow
            else "unavailable"
        )
        automation_warnings: list[str] = []
        if failed:
            automation_warnings.append(
                f"{failed} automation configuration(s) could not be read."
            )
        if pending_not_loaded:
            automation_warnings.append(
                f"{pending_not_loaded} written automation(s) are stored but not loaded yet."
            )
        if unreconciled_writes or journal_overflow:
            automation_warnings.append(
                f"{PENDING_WRITE_UNRECONCILED}: {unreconciled_writes} journaled write(s) not accounted for"
                + (
                    f"; journal overflowed by {journal_overflow_count} write(s), so a written automation"
                    " that is not loaded yet cannot be ruled out until the add-on restarts."
                    if journal_overflow
                    else "."
                )
            )
        if unverified_loaded:
            automation_warnings.append(
                f"{LOADED_CONFIG_UNAVAILABLE}: loaded configuration of {len(unverified_loaded)} automation(s)"
                " could not be read; their stored configuration was analyzed but what is running is unverified."
            )
        elif loaded_source_failure == "loaded_source_unsupported":
            automation_warnings.append(
                "loaded_source_unsupported: the WebSocket client has no batch read;"
                " stored configuration was read as before HAMCP-209."
            )
        elif loaded_source_failure is not None:
            automation_warnings.append(
                "Loaded automation configuration was unavailable; stored configuration was read instead."
            )
        if automation_inventory_overflow_count:
            automation_warnings.append(
                f"{automation_inventory_overflow_count} automation source(s) exceeded the bounded provider inventory."
            )
        reported_failure_sources = {
            item.source_id
            for item in obligations
            if item.source_type == "automation"
            and item.outcome == "coverage_failure"
            and item.reason_code in (
                {
                    LOADED_CONFIG_UNAVAILABLE,
                    PENDING_WRITE_UNRECONCILED,
                    *(failure.reason_code for failure in automation_read_failures),
                }
            )
        }
        bounded_failures = max(
            0,
            len(automation_coverage_failure_sources - reported_failure_sources)
            - (1 if automation_inventory_overflow_count else 0),
        )
        if bounded_failures:
            automation_warnings.append(
                f"{bounded_failures} automation configuration(s) exceeded dependency-analysis coverage bounds."
            )
        coverage.append(
            SourceCoverageItem(
                "automation", self.provider_id, ProviderCapability.AUTOMATION_CONFIG.value,
                automation_status, sum(item.source_type == "automation" for item in findings), automation_failed_items,
                automation_warnings,
                (time.perf_counter() - auto_started) * 1000,
                policy=automation_source_policy,
                obligation_ledger_completeness=automation_status,
                obligation_ledger_failed_item_count=(
                    automation_failed_items
                ),
            )
        )
        blueprint_coverage_failure_sources = {
            item.source_id
            for item in obligations
            if item.source_type == "blueprint"
            and item.outcome == "coverage_failure"
        }
        blueprint_failed_items = max(
            blueprint_failures,
            len(blueprint_coverage_failure_sources),
        )
        blueprint_status = (
            "complete" if blueprint_failed_items == 0 else "partial"
        )
        blueprint_warnings: list[str] = []
        if blueprint_failures:
            blueprint_warnings.append(
                f"{blueprint_failures} blueprint source(s) could not be resolved; input findings were retained."
            )
        bounded_blueprint_failures = max(
            0, blueprint_failed_items - blueprint_failures
        )
        if bounded_blueprint_failures:
            blueprint_warnings.append(
                f"{bounded_blueprint_failures} blueprint source(s) exceeded dependency-analysis coverage bounds."
            )
        coverage.append(
            SourceCoverageItem(
                "blueprint", self.provider_id, ProviderCapability.BLUEPRINT_SOURCE.value,
                blueprint_status, sum(item.relation.startswith("blueprint") for item in findings), blueprint_failed_items,
                blueprint_warnings,
                (time.perf_counter() - auto_started) * 1000,
                obligation_ledger_completeness=blueprint_status,
                obligation_ledger_failed_item_count=(
                    blueprint_failed_items
                ),
            )
        )
        for source_type in SOURCE_TYPES:
            if source_type in {"automation", "blueprint"}:
                continue
            coverage.append(
                SourceCoverageItem(
                    source_type, "none", f"{source_type}_configuration", "unavailable", 0, 0,
                    # HAMCP-707: say what this row covers, not a beta limit.
                    [f"The dependency index itself does not read {source_type} configuration; "
                     f"{source_type} references appear only when the separate {source_type} source read supplies them."],
                    0.0,
                )
            )
        coverage.append(
            SourceCoverageItem(
                "entity_metadata", self.provider_id, ProviderCapability.CURRENT_ENTITY_STATE.value,
                "partial" if registry_warning else "complete", len(metadata), 1 if registry_warning else 0,
                [
                    *registry_warning,
                    *(
                        [EFFECT_DISPLAY_UNVERIFIED_WARNING.format(count=effect_display_unverified)]
                        if effect_display_unverified
                        else []
                    ),
                ],
                (time.perf_counter() - state_started) * 1000, False,
                "transitional_direct exact administrative read",
            )
        )
        parsing_ms = (time.perf_counter() - parse_started) * 1000
        # Keep scripts outside the helper ledger and its registry-selector budgets.
        # Only entity_dependency_analysis consumes this diagnostic partition.
        from .script_sources import collect_script_diagnostics
        # HAMCP-801 S4: when each source phase started and how long it took,
        # offsets from the scan start; an outcome, never exception text.
        phases: list[dict[str, Any]] = []

        def phase_done(name: str, began: float, outcome: str) -> None:
            phases.append({
                "phase": name,
                "start_offset_ms": round((began - scan_started) * 1000, 3),
                "elapsed_ms": round((time.perf_counter() - began) * 1000, 3),
                "outcome": outcome,
            })

        script_diagnostics = None
        began = time.perf_counter()
        if self.script_reader_factory is not None:
            script_diagnostics = await collect_script_diagnostics(
                states, registry, registry_complete=entity_registry_complete,
                reader_factory=lambda: script_reader, secret=self.secret,
                concurrency=self.concurrency,
                automation_documents=tuple(automation_call_documents),
                selection=script_selection,
                loaded=loaded_script_source,
            )
            self._settle_pending_script_writes(
                script_pending_snapshot, loaded_script_source.verified,
            )
            request_counts["delegated_script_configuration"] += script_diagnostics.profile["read_attempts"]
            request_time_ms["delegated_script_configuration"] += script_diagnostics.profile["read_time_ms"]
            maximum_concurrency = max(maximum_concurrency, script_diagnostics.profile["maximum_concurrent_reads"])
        phase_done("script_diagnostics", began,
                   "completed" if script_diagnostics is not None else "not_configured")
        # HAMCP-227: scenes, groups and templates reuse the inventories read
        # above (no request); dashboards come from the reviewed reads.
        # HAMCP-277: the dashboard phase starts here, after the other sources,
        # so their requests cannot spend its DASHBOARD_SCAN_SECONDS budget.
        from .global_sources import collect_dashboard_sources, collect_global_sources
        from .script_sources import create_script_reader
        from .yaml_sources import collect_yaml_sources
        # HAMCP-264: at most four fixed YAML reads, inside their own phase deadline.
        began = time.perf_counter()
        yaml_sources = await collect_yaml_sources(
            create_script_reader(self.yaml_reader_factory), registry,
            registry_complete=entity_registry_complete, secret=self.secret,
            options_reader=create_script_reader(self.options_reader_factory),
        )
        if yaml_sources.profile["read_attempts"]:
            request_counts["yaml_configuration"] += yaml_sources.profile["read_attempts"]
            request_time_ms["yaml_configuration"] += yaml_sources.profile["read_time_ms"]
        # R1-08: any other unavailable reason (a reader of the wrong purpose,
        # a lapsed provider authority) read nothing: failed, not completed.
        yaml_reason = yaml_sources.profile.get("reason")
        phase_done("yaml_sources", began,
                   "not_configured" if yaml_reason == "yaml_reader_not_admitted"
                   else "failed" if yaml_reason else "completed")
        dashboards = None
        began = time.perf_counter()
        dashboard_outcome = "not_configured"
        if dashboard_reader is not None:
            try:
                dashboards = await collect_dashboard_sources(dashboard_reader, secret=self.secret)
                dashboard_outcome = "completed"
            except asyncio.CancelledError:
                raise
            except Exception:
                # The no-reader rows, but the profile says the admitted reader
                # failed: the refresh publish guard withholds on it (HAMCP-801 S3).
                dashboards = await collect_dashboard_sources(None, secret=self.secret)
                dashboards["profile"]["reader"] = "failed"
                dashboard_outcome = "failed"
        phase_done("dashboards", began, dashboard_outcome)
        began = time.perf_counter()
        global_sources = await collect_global_sources(
            states, registry, registry_complete=entity_registry_complete,
            secret=self.secret, dashboards=dashboards, yaml_sources=yaml_sources,
        )
        phase_done("global_sources", began, "completed")
        dashboard_profile = global_sources.profile["dashboard"]
        if dashboard_profile["list_requests"]:
            request_counts["dashboard_list"] += dashboard_profile["list_requests"]
        if dashboard_profile["read_attempts"]:
            request_counts["dashboard_configuration"] += dashboard_profile["read_attempts"]
            request_time_ms["dashboard_configuration"] += dashboard_profile["read_time_ms"]
        service_references = _merged_service_references(
            ServiceReferences(
                references=tuple(service_refs),
                documents=service_documents,
                gaps=service_gaps,
            ),
            script_diagnostics,
            yaml_sources,
        )
        target_references = await _collect_target_references(
            request, self.websocket_client,
            steps=target_steps, gaps=target_gaps, documents=target_documents,
            yaml_sources=yaml_sources, entity_rows=registry,
            entity_registry_complete=entity_registry_complete,
            script_diagnostics=script_diagnostics,
            registry_reads=registry_reads,
        )
        return DependencyScanResult(
            findings,
            dynamic,
            metadata,
            coverage,
            profile={
                "request_count": sum(request_counts.values()),
                "request_count_by_operation": dict(sorted(request_counts.items())),
                "time_by_operation_ms": {
                    key: round(value, 3) for key, value in sorted(request_time_ms.items())
                },
                "automation_count": len(automations),
                "automation_config_source": automation_config_source,
                "automation_config_source_counts": {
                    LOADED_AUTOMATION_SOURCE: source_counts["loaded_websocket"],
                    STORED_AUTOMATION_SOURCE: source_counts["stored_rest"],
                },
                "stored_config_fallback_reasons": dict(sorted(fallback_reasons.items())),
                "automation_partial_reasons": automation_partial_reasons,
                LOADED_CONFIG_UNAVAILABLE: len(unverified_loaded),
                "loaded_config_connection_count": loaded_connection_count,
                "loaded_config_command_count": loaded_command_count,
                "loaded_script_command_count": 2 * len(script_entities) if loaded_command_count else 0,
                **_script_source_profile(
                    script_diagnostics, script_journal_overflow_count,
                ),
                "effect_display_registry": (
                    effect_display_registry.sources
                    if effect_display_registry is not None
                    else {}
                ),
                "effect_display_unverified_profiles": effect_display_unverified,
                "pending_write_journal": {
                    "pending_at_build": len(pending_snapshot),
                    "overflow_at_build": journal_overflow,
                    "overflow_write_count": journal_overflow_count,
                    "unreconciled": unreconciled_writes,
                    "verified_cleared": len(verified_pending & set(pending_snapshot)),
                    "not_loaded": pending_not_loaded,
                },
                "script_diagnostics": script_diagnostics.profile if script_diagnostics is not None else {},
                "global_sources": global_sources.profile,
                "phases": phases,
                "dependency_obligation_count": len(obligations),
                "dependency_coverage_failure_count": sum(
                    item.outcome == "coverage_failure"
                    for item in obligations
                ),
                "inventory_calls_duplicated": False,
                "state_inventory_reused": True,
                "entity_registry_snapshot_reused": True,
                "configured_max_concurrency": self.concurrency,
                "observed_max_concurrency": maximum_concurrency,
                # Cumulative wait is per-request effort, not elapsed wall time.
                "queue_wait_ms": round(sum(queue_wait_samples_ms), 3),
                "cumulative_queue_wait_ms": round(sum(queue_wait_samples_ms), 3),
                "maximum_single_request_queue_wait_ms": round(
                    max(queue_wait_samples_ms, default=0.0), 3
                ),
                "average_request_queue_wait_ms": round(
                    sum(queue_wait_samples_ms) / len(queue_wait_samples_ms)
                    if queue_wait_samples_ms else 0.0,
                    3,
                ),
                "network_attempt_time_ms": round(sum(request_time_ms.values()), 3),
                "parsing_indexing_time_ms": round(parsing_ms, 3),
                "scan_wall_time_ms": round((time.perf_counter() - scan_started) * 1000, 3),
                "build_wall_clock_ms": round((time.perf_counter() - scan_started) * 1000, 3),
            },
            home_assistant_version=home_assistant_version,
            home_assistant_version_status=home_assistant_version_status,
            semantic_evidence=semantic_evidence,
            script_diagnostics=script_diagnostics,
            global_sources=global_sources,
            state_trigger_values=state_trigger_values,
            expand_snapshot_evidence=expand_snapshot_evidence,
            service_references=service_references,
            target_references=target_references,
            automation_action_profiles=automation_action_profiles,
            automation_read_failures=automation_read_failures,
            label_memberships=label_memberships,
            label_membership_fingerprints=(
                label_membership_fingerprints
            ),
            label_membership_complete=label_membership_complete,
            label_membership_truncated=(
                label_membership_truncated
            ),
            label_registry_complete=label_registry_complete,
            label_selector_authority=label_selector_authority,
            obligations=obligations,
            obligation_ledger_model=OBLIGATION_LEDGER_MODEL,
        )


def _read_blueprint_with_status(
    path: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    if not path or not path.endswith((".yaml", ".yml")):
        return None, "blueprint_source_unavailable"
    try:
        import yaml
    except ImportError:
        return None, "blueprint_parser_unavailable"
    for base in ("/homeassistant/blueprints", "/config/blueprints"):
        root = Path(base, "automation").resolve()
        candidate = Path(root, path).resolve()
        if root not in candidate.parents or not candidate.is_file():
            continue
        try:
            class BlueprintLoader(yaml.SafeLoader):
                pass
            BlueprintLoader.add_constructor(
                "!input", lambda loader, node: {"__blueprint_input__": loader.construct_scalar(node)}
            )
            with candidate.open("rb") as handle:
                payload = handle.read(MAX_BLUEPRINT_SOURCE_BYTES + 1)
            if len(payload) > MAX_BLUEPRINT_SOURCE_BYTES:
                return None, "blueprint_source_limit_exceeded"
            value = yaml.load(
                payload.decode("utf-8"), Loader=BlueprintLoader
            )
            return (
                (value, None)
                if isinstance(value, dict)
                else (None, "blueprint_source_invalid")
            )
        except Exception:
            return None, "blueprint_source_unavailable"
    return None, "blueprint_source_unavailable"


def _read_blueprint(path: str | None) -> dict[str, Any] | None:
    """Compatibility wrapper for other read-only Engineering providers."""

    value, _reason = _read_blueprint_with_status(path)
    return value


def _resolve_blueprint_inputs(
    blueprint_config: dict[str, Any],
    automation_config: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Resolve bounded ``!input`` markers without executing templates."""

    use_blueprint = automation_config.get("use_blueprint")
    supplied = (
        use_blueprint.get("input", {})
        if isinstance(use_blueprint, dict)
        else {}
    )
    supplied = supplied if isinstance(supplied, dict) else {}
    blueprint_metadata = blueprint_config.get("blueprint")
    input_definitions = (
        blueprint_metadata.get("input", {})
        if isinstance(blueprint_metadata, dict)
        else {}
    )
    input_definitions = (
        input_definitions if isinstance(input_definitions, dict) else {}
    )
    work_units = 0
    complete = True

    def resolve(value: Any, depth: int) -> Any:
        nonlocal work_units, complete
        work_units += 1
        if (
            work_units > MAX_BLUEPRINT_RESOLUTION_NODES
            or depth > MAX_BLUEPRINT_RESOLUTION_DEPTH
        ):
            complete = False
            return {"__blueprint_input__": "resolution_limit"}
        if isinstance(value, dict):
            if set(value) == {"__blueprint_input__"}:
                name = value.get("__blueprint_input__")
                if isinstance(name, str) and name in supplied:
                    return resolve(supplied[name], depth + 1)
                definition = input_definitions.get(name)
                if isinstance(definition, dict) and "default" in definition:
                    return resolve(definition["default"], depth + 1)
                return {"__blueprint_input__": str(name)[:128]}
            return {
                str(key): resolve(item, depth + 1)
                for key, item in value.items()
                if complete
            }
        if isinstance(value, list):
            return [resolve(item, depth + 1) for item in value if complete]
        if isinstance(value, tuple):
            return [resolve(item, depth + 1) for item in value if complete]
        return value

    resolved = resolve(blueprint_config, 0)
    return (
        resolved if isinstance(resolved, dict) else {},
        bool(complete and isinstance(resolved, dict)),
    )


def _build_expand_snapshot_evidence(
    *,
    states: list[Any],
    entity_registry: list[Any],
    entity_registry_complete: bool,
) -> ExpandSnapshotEvidence:
    """Project bounded Home Assistant group/zone expansion authority.

    ``StateExtension.expand`` uses both state attributes and the live entity
    source integration.  The entity registry's immutable ``platform`` field is
    the admitted source evidence available to this provider scan.  Absence or
    malformed evidence is retained as ``unknown`` and cannot prove exclusion.
    """

    state_inventory_complete = True
    source_inventory_complete = bool(entity_registry_complete)
    state_records: dict[str, dict[str, Any]] = {}
    duplicate_states: set[str] = set()
    # HAMCP-301: each rejected state record is attributed or counted, so a
    # rejection outside a target's container domains need not hold it.
    attributable_rejections: set[str] = set()
    unattributable_rejections = 0
    states_bounded = len(states) <= MAX_EXPAND_SNAPSHOT_ENTITIES
    if not states_bounded:
        state_inventory_complete = False
        bounded_states: list[Any] = []
    else:
        bounded_states = states
    for raw in sorted(
        bounded_states,
        key=lambda value: (
            str(value.get("entity_id", ""))
            if isinstance(value, dict)
            else ""
        ),
    ):
        if not isinstance(raw, dict):
            state_inventory_complete = False
            unattributable_rejections += 1
            continue
        entity_id = raw.get("entity_id")
        attributes = raw.get("attributes")
        if (
            not isinstance(entity_id, str)
            or not valid_entity_id(entity_id)
            or not isinstance(attributes, dict)
        ):
            state_inventory_complete = False
            attributed = expand_state_rejection_entity_id(raw)
            if attributed is None:
                unattributable_rejections += 1
            else:
                attributable_rejections.add(attributed)
            continue
        if entity_id in state_records:
            duplicate_states.add(entity_id)
            state_inventory_complete = False
            # Both copies must pass; the first copy's attributes are retained.
            if (
                expand_state_rejection_entity_id(raw) is None
                or "entity_id" in state_records[entity_id]
            ):
                unattributable_rejections += 1
            else:
                attributable_rejections.add(entity_id)
            continue
        state_records[entity_id] = attributes
    state_rejections: ExpandStateRejectionEvidence | None = None
    if states_bounded:
        attributable_ids = tuple(
            sorted(
                attributable_rejections,
                key=lambda value: value.encode("utf-8"),
            )
        )
        state_rejections = ExpandStateRejectionEvidence(
            attributable_entity_ids=attributable_ids,
            unattributable_count=unattributable_rejections,
            fingerprint=hashlib.sha256(
                json.dumps(
                    {
                        "model": EXPAND_LOOKUP_MODEL,
                        "attributable_entity_ids": list(attributable_ids),
                        "unattributable_count": unattributable_rejections,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                ).encode("utf-8")
            ).hexdigest(),
        )

    source_domains: dict[str, str] = {}
    invalid_sources: set[str] = set()
    seen_source_ids: set[str] = set()
    if len(entity_registry) > MAX_EXPAND_SNAPSHOT_ENTITIES:
        source_inventory_complete = False
        bounded_registry: list[Any] = []
    else:
        bounded_registry = entity_registry
    for raw in sorted(
        bounded_registry,
        key=lambda value: (
            str(value.get("entity_id", ""))
            if isinstance(value, dict)
            else ""
        ),
    ):
        if not isinstance(raw, dict):
            source_inventory_complete = False
            continue
        entity_id = raw.get("entity_id")
        source_domain = raw.get("platform")
        if not isinstance(entity_id, str) or not valid_entity_id(entity_id):
            source_inventory_complete = False
            continue
        if entity_id in seen_source_ids:
            invalid_sources.add(entity_id)
            source_domains.pop(entity_id, None)
            source_inventory_complete = False
            continue
        seen_source_ids.add(entity_id)
        if not _valid_expand_source_domain(source_domain):
            invalid_sources.add(entity_id)
            source_domains.pop(entity_id, None)
            source_inventory_complete = False
            continue
        if entity_id in invalid_sources:
            source_inventory_complete = False
            continue
        source_domains[entity_id] = source_domain

    projected: dict[str, ExpandEntitySnapshotEvidence] = {}
    for entity_id, attributes in state_records.items():
        domain = entity_id.split(".", 1)[0]
        source_domain = source_domains.get(entity_id)
        if entity_id in duplicate_states:
            expandable_kind = "unknown"
            member_attribute = None
            failure_reason = "expand_state_identity_conflict"
        elif domain == "group":
            expandable_kind = "group"
            member_attribute = "entity_id"
            failure_reason = None
        elif domain == "zone":
            expandable_kind = "zone"
            member_attribute = "persons"
            failure_reason = None
        elif entity_id in invalid_sources:
            expandable_kind = "unknown"
            member_attribute = None
            failure_reason = "expand_entity_source_malformed"
        elif source_domain == "group":
            expandable_kind = "group"
            member_attribute = "entity_id"
            failure_reason = None
        elif source_domain is None:
            expandable_kind = "unknown"
            member_attribute = None
            failure_reason = (
                "expand_entity_source_unavailable"
                if source_inventory_complete
                else "expand_source_inventory_unavailable"
            )
        else:
            expandable_kind = "leaf"
            member_attribute = None
            failure_reason = None

        members: tuple[str, ...] = ()
        membership_complete = expandable_kind in {"leaf", "unknown"}
        membership_count = 0
        membership_material: list[str] = []
        if member_attribute is not None:
            raw_members = attributes.get(member_attribute)
            if raw_members is None:
                raw_members = []
            if not isinstance(raw_members, (list, tuple)):
                membership_complete = False
                failure_reason = "expand_membership_malformed"
                membership_material = [
                    "invalid_type:" + type(raw_members).__name__
                ]
            else:
                bounded_raw_members = raw_members[
                    : MAX_EXPAND_MEMBERS_PER_ENTITY + 1
                ]
                valid_members = {
                    value
                    for value in bounded_raw_members
                    if isinstance(value, str) and valid_entity_id(value)
                }
                membership_material = sorted(valid_members)
                membership_count = len(membership_material)
                if any(
                    not isinstance(value, str)
                    or not valid_entity_id(value)
                    for value in bounded_raw_members
                ):
                    membership_complete = False
                    failure_reason = "expand_membership_malformed"
                elif len(raw_members) > MAX_EXPAND_MEMBERS_PER_ENTITY:
                    membership_complete = False
                    failure_reason = "expand_membership_limit_exceeded"
                else:
                    membership_complete = True
                members = tuple(
                    membership_material[:MAX_EXPAND_MEMBERS_PER_ENTITY]
                )
        membership_fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "model": EXPAND_LOOKUP_MODEL,
                    "entity_id": entity_id,
                    "source_domain": source_domain,
                    "expandable_kind": expandable_kind,
                    "member_attribute": member_attribute,
                    "members": membership_material,
                    "membership_count": membership_count,
                    "membership_complete": membership_complete,
                    "failure_reason": failure_reason,
                },
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()
        projected[entity_id] = ExpandEntitySnapshotEvidence(
            entity_id=entity_id,
            source_domain=source_domain,
            expandable_kind=expandable_kind,
            member_entity_ids=members,
            membership_complete=membership_complete,
            membership_count=membership_count,
            membership_fingerprint=membership_fingerprint,
            failure_reason=failure_reason,
        )
    return ExpandSnapshotEvidence(
        entities=projected,
        state_inventory_complete=state_inventory_complete,
        source_inventory_complete=source_inventory_complete,
        state_rejections=state_rejections,
    )


def _strict_canonical_json_bytes(value: Any) -> bytes:
    """Return complete canonical JSON bytes without coercion or repair."""

    encoded_size = 0
    node_count = 0

    def charge(size: int) -> None:
        nonlocal encoded_size
        encoded_size += size
        if encoded_size > MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES:
            raise ValueError("canonical JSON record exceeds the byte bound")

    def count_node() -> None:
        nonlocal node_count
        node_count += 1
        if node_count > MAX_ENTITY_REGISTRY_CANONICAL_RECORD_NODES:
            raise ValueError("canonical JSON record exceeds the node bound")

    def charge_string(value: str) -> None:
        charge(2)
        for character in value:
            codepoint = ord(character)
            if codepoint in {0x22, 0x5C} or codepoint in {
                0x08,
                0x09,
                0x0A,
                0x0C,
                0x0D,
            }:
                charge(2)
            elif codepoint < 0x20:
                charge(6)
            elif codepoint <= 0x7F:
                charge(1)
            elif codepoint <= 0x7FF:
                charge(2)
            elif 0xD800 <= codepoint <= 0xDFFF:
                raise TypeError("canonical JSON strings must be valid Unicode")
            elif codepoint <= 0xFFFF:
                charge(3)
            else:
                charge(4)

    def validate(item: Any, *, depth: int = 0) -> None:
        if depth > MAX_ENTITY_REGISTRY_CANONICAL_RECORD_DEPTH:
            raise ValueError("canonical JSON nesting exceeds the bound")
        count_node()
        if isinstance(item, dict):
            if any(type(key) is not str for key in item):
                raise TypeError("canonical JSON mapping keys must be strings")
            charge(2)
            for index, (key, nested) in enumerate(item.items()):
                if index:
                    charge(1)
                count_node()
                charge_string(key)
                charge(1)
                validate(nested, depth=depth + 1)
            return
        if isinstance(item, list):
            charge(2)
            for index, nested in enumerate(item):
                if index:
                    charge(1)
                validate(nested, depth=depth + 1)
            return
        if item is None:
            charge(4)
            return
        if type(item) is str:
            charge_string(item)
            return
        if type(item) is bool:
            charge(4 if item else 5)
            return
        if type(item) is int:
            charge(len(str(item)))
            return
        if type(item) is float and math.isfinite(item):
            charge(
                len(
                    json.dumps(
                        item,
                        allow_nan=False,
                        separators=(",", ":"),
                    )
                )
            )
            return
        raise TypeError("unsupported canonical JSON value")

    validate(value)
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES:
        raise ValueError("canonical JSON record exceeds the byte bound")
    return encoded


def _bounded_registry_canonical_bytes(
    value: Any,
    *,
    retained_bytes: int,
) -> tuple[bytes | None, int, bool]:
    """Canonicalize one record without exceeding aggregate retention."""

    try:
        canonical = _strict_canonical_json_bytes(value)
    except (TypeError, ValueError, OverflowError):
        return None, retained_bytes, False
    if len(canonical) > (
        MAX_ENTITY_REGISTRY_CANONICAL_TOTAL_BYTES - retained_bytes
    ):
        return None, retained_bytes, True
    return canonical, retained_bytes + len(canonical), False


def _deduplicate_identical_entity_registry_records(
    entity_registry: list[Any],
) -> list[Any]:
    """Collapse only bounded, fully canonical-identical entity records.

    The raw response bound is authoritative and is evaluated before this
    helper is called.  Invalid, unsupported, or conflicting records are kept
    byte-for-byte in their original order so downstream completeness checks
    continue to fail closed.
    """

    if len(entity_registry) > MAX_EXPAND_SNAPSHOT_ENTITIES:
        return entity_registry

    groups: dict[str, list[tuple[int, bytes | None]]] = defaultdict(list)
    canonical_retained_bytes = 0
    for index, item in enumerate(entity_registry):
        if not isinstance(item, dict):
            continue
        entity_id = item.get("entity_id")
        if not isinstance(entity_id, str) or not valid_entity_id(entity_id):
            continue
        canonical, canonical_retained_bytes, _bound_exceeded = (
            _bounded_registry_canonical_bytes(
                item,
                retained_bytes=canonical_retained_bytes,
            )
        )
        groups[entity_id].append((index, canonical))

    duplicate_indexes: set[int] = set()
    for records in groups.values():
        if len(records) < 2:
            continue
        canonical_values = {canonical for _, canonical in records}
        if None not in canonical_values and len(canonical_values) == 1:
            duplicate_indexes.update(index for index, _ in records[1:])

    if not duplicate_indexes:
        return entity_registry
    return [
        item
        for index, item in enumerate(entity_registry)
        if index not in duplicate_indexes
    ]


# HAMCP-805 (E3): the sliced deduplication hops every this many rows, and
# every this many canonical bytes, since 250 rows near the 64 KiB record bound
# took seconds in one slice.
DEDUPE_SLICE_ROWS = 250
DEDUPE_SLICE_BYTES = 2 * 1024 * 1024


async def _deduplicate_identical_entity_registry_records_sliced(
    entity_registry: list[Any],
) -> list[Any]:
    """``_deduplicate_identical_entity_registry_records`` in cooperative slices.

    HAMCP-805 (E3). The scan awaits this twin; the whole-list helper stays as
    the reference it must equal. The retained-byte budget carries across
    slices, never resets per slice, and the first record of an identical
    group is kept, so the result is the whole-list result. Kept as its own
    code, not shared with the helper, so a change to either side's
    tie-break or budget fails the equality test.
    """

    if len(entity_registry) > MAX_EXPAND_SNAPSHOT_ENTITIES:
        return entity_registry

    groups: dict[str, list[tuple[int, bytes | None]]] = defaultdict(list)
    canonical_retained_bytes = 0
    slice_bytes = 0
    for index, item in enumerate(entity_registry):
        if index and (index % DEDUPE_SLICE_ROWS == 0 or slice_bytes >= DEDUPE_SLICE_BYTES):
            await yield_to_due_work()
            slice_bytes = 0
        if not isinstance(item, dict):
            continue
        entity_id = item.get("entity_id")
        if not isinstance(entity_id, str) or not valid_entity_id(entity_id):
            continue
        canonical, canonical_retained_bytes, _bound_exceeded = (
            _bounded_registry_canonical_bytes(
                item,
                retained_bytes=canonical_retained_bytes,
            )
        )
        # A record that was not retained may still have been encoded up to
        # the record bound; count it at that bound.
        slice_bytes += (
            len(canonical)
            if canonical is not None
            else MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES
        )
        groups[entity_id].append((index, canonical))

    duplicate_indexes: set[int] = set()
    for records in groups.values():
        if len(records) < 2:
            continue
        canonical_values = {canonical for _, canonical in records}
        if None not in canonical_values and len(canonical_values) == 1:
            duplicate_indexes.update(index for index, _ in records[1:])

    if not duplicate_indexes:
        return entity_registry
    return [
        item
        for index, item in enumerate(entity_registry)
        if index not in duplicate_indexes
    ]


def _selector_identity_fingerprint(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _build_label_membership_evidence(
    selectors: list[str],
    *,
    entity_registry: list[Any],
    label_registry: list[Any],
    entity_inventory_available: bool = True,
    label_inventory_available: bool = True,
    selector_inventory_complete: bool = True,
    label_inventory_raw_bound_exceeded: bool = False,
) -> LabelMembershipEvidence:
    """Resolve literal labels with admitted Home Assistant lookup semantics.

    Home Assistant 2026.7.2, 2026.8.0, 2026.8.1, 2026.9.0, and 2026.9.1 all
    use an exact label-ID lookup first, then a normalized-name index where
    normalization is exactly ``name.casefold().replace(" ", "")``.  The
    provider has already bound the running release to that reviewed semantic
    registry before this helper is called.
    """

    distinct_selectors = sorted(
        {
            item
            for item in selectors
            if isinstance(item, str) and item
        },
        key=lambda item: item.encode("utf-8"),
    )
    selector_bound_exceeded = bool(
        len(distinct_selectors) > MAX_LITERAL_LABEL_SELECTORS
        or not selector_inventory_complete
    )
    ordered_selectors = tuple(
        distinct_selectors[:MAX_LITERAL_LABEL_SELECTORS]
    )
    label_inventory_bounded = bool(
        label_inventory_available
        and not label_inventory_raw_bound_exceeded
        and len(label_registry) <= MAX_LABEL_REGISTRY_ENTRIES
    )
    retained_label_registry = label_registry[:MAX_LABEL_REGISTRY_ENTRIES]
    parsed_labels: list[tuple[Any, Any, bool]] = []
    label_id_counts: Counter[str] = Counter()
    normalized_name_counts: Counter[str] = Counter()
    label_inventory_canonical = label_inventory_bounded
    for item in retained_label_registry:
        if not isinstance(item, dict):
            parsed_labels.append((None, None, False))
            label_inventory_canonical = False
            continue
        label_id = item.get("label_id")
        name = item.get("name")
        valid = bool(
            isinstance(label_id, str)
            and 0 < len(label_id) <= 255
            and isinstance(name, str)
            and 0 < len(name) <= 255
        )
        parsed_labels.append((label_id, name, valid))
        if not valid:
            label_inventory_canonical = False
            continue
        normalized_name = name.casefold().replace(" ", "")
        label_id_counts[label_id] += 1
        normalized_name_counts[normalized_name] += 1
    if any(count != 1 for count in label_id_counts.values()) or any(
        count != 1 for count in normalized_name_counts.values()
    ):
        label_inventory_canonical = False

    label_lookup_resolutions: dict[str, tuple[str, str | None]] = {}
    label_ids_by_selector: dict[str, str | None] = {}
    label_selector_complete: dict[str, bool] = {}
    failure_reasons: dict[str, set[str]] = {
        selector: set() for selector in ordered_selectors
    }
    for selector in ordered_selectors:
        exact_matches = [
            (label_id, name, valid)
            for label_id, name, valid in parsed_labels
            if label_id == selector
        ]
        if exact_matches:
            label_ids_by_selector[selector] = selector
            label_lookup_resolutions[selector] = ("label_id", selector)
            label_selector_complete[selector] = bool(
                label_inventory_bounded
                and len(exact_matches) == 1
                and exact_matches[0][2]
                and label_id_counts[selector] == 1
            )
            if label_inventory_raw_bound_exceeded:
                failure_reasons[selector].add(
                    "label_registry_raw_bound_exceeded"
                )
            elif not label_inventory_available:
                failure_reasons[selector].add(
                    "label_inventory_unavailable"
                )
            elif len(label_registry) > MAX_LABEL_REGISTRY_ENTRIES:
                failure_reasons[selector].add(
                    "label_registry_raw_bound_exceeded"
                )
            elif not exact_matches[0][2]:
                failure_reasons[selector].add(
                    "label_identity_malformed"
                )
            elif len(exact_matches) != 1 or label_id_counts[selector] != 1:
                failure_reasons[selector].add(
                    "label_identity_conflicting"
                )
            continue

        normalized_selector = selector.casefold().replace(" ", "")
        name_matches = [
            (label_id, name, valid)
            for label_id, name, valid in parsed_labels
            if isinstance(name, str)
            and name.casefold().replace(" ", "") == normalized_selector
        ]
        if name_matches:
            resolved_label_id = (
                name_matches[0][0]
                if len(name_matches) == 1
                and isinstance(name_matches[0][0], str)
                else None
            )
            label_ids_by_selector[selector] = resolved_label_id
            label_lookup_resolutions[selector] = (
                "normalized_name",
                resolved_label_id,
            )
            label_selector_complete[selector] = bool(
                label_inventory_canonical
                and len(name_matches) == 1
                and name_matches[0][2]
                and resolved_label_id is not None
            )
            if label_inventory_raw_bound_exceeded:
                failure_reasons[selector].add(
                    "label_registry_raw_bound_exceeded"
                )
            elif not label_inventory_available:
                failure_reasons[selector].add(
                    "label_inventory_unavailable"
                )
            elif len(label_registry) > MAX_LABEL_REGISTRY_ENTRIES:
                failure_reasons[selector].add(
                    "label_registry_raw_bound_exceeded"
                )
            elif not label_selector_complete[selector]:
                failure_reasons[selector].add(
                    "label_identity_conflicting_or_malformed"
                )
            continue

        label_ids_by_selector[selector] = None
        label_lookup_resolutions[selector] = ("missing", None)
        # Missing-label exclusion depends on the complete registry.  Exact-ID
        # selection above is the only lookup whose precedence can isolate it
        # from a malformed unrelated label record.
        label_selector_complete[selector] = label_inventory_canonical
        if label_inventory_raw_bound_exceeded:
            failure_reasons[selector].add(
                "label_registry_raw_bound_exceeded"
            )
        elif not label_inventory_available:
            failure_reasons[selector].add("label_inventory_unavailable")
        elif len(label_registry) > MAX_LABEL_REGISTRY_ENTRIES:
            failure_reasons[selector].add(
                "label_registry_raw_bound_exceeded"
            )
        elif not label_inventory_canonical:
            failure_reasons[selector].add(
                "label_identity_conflicting_or_malformed"
            )

    if selector_bound_exceeded:
        for selector in ordered_selectors:
            failure_reasons[selector].add(
                "literal_label_selector_bound_exceeded"
            )

    memberships: dict[str, set[str]] = {
        selector: set() for selector in ordered_selectors
    }
    raw_entity_record_count = len(entity_registry)
    raw_bound_exceeded = bool(
        raw_entity_record_count > MAX_EXPAND_SNAPSHOT_ENTITIES
    )
    entity_selector_complete: dict[str, bool] = {
        selector: bool(entity_inventory_available and not raw_bound_exceeded)
        for selector in ordered_selectors
    }
    identical_duplicates: Counter[str] = Counter()
    conflicting_duplicates: Counter[str] = Counter()
    malformed_relevant: Counter[str] = Counter()
    malformed_entity_ids: dict[str, set[str]] = defaultdict(set)
    malformed_unattributable: Counter[str] = Counter()
    if not entity_inventory_available:
        for selector in ordered_selectors:
            failure_reasons[selector].add(
                "entity_inventory_unavailable"
            )
    if raw_bound_exceeded:
        for selector in ordered_selectors:
            failure_reasons[selector].add(
                "entity_registry_raw_bound_exceeded"
            )

        def canonical_registry_key(value: Any) -> tuple[Any, ...]:
            """Order an oversized raw response without semantic repair."""

            if not isinstance(value, dict):
                return (1, b"", ())
            raw_entity_id = value.get("entity_id")
            raw_labels = value.get("labels", [])
            if (
                not isinstance(raw_entity_id, str)
                or not valid_entity_id(raw_entity_id)
                or not isinstance(raw_labels, list)
                or len(raw_labels) > MAX_ENTITY_LABELS
                or any(
                    not isinstance(label, str)
                    or not label
                    or len(label) > 255
                    for label in raw_labels
                )
            ):
                return (1, b"", ())
            labels = tuple(
                sorted(
                    {label.encode("utf-8") for label in raw_labels}
                )
            )
            try:
                canonical_digest = hashlib.sha256(
                    _strict_canonical_json_bytes(value)
                ).digest()
            except (TypeError, ValueError, OverflowError):
                canonical_digest = b""
            return (
                0,
                raw_entity_id.encode("utf-8"),
                labels,
                canonical_digest,
            )

        # ``nsmallest`` traverses the supplied snapshot while retaining only
        # the admitted prefix.  Equivalent oversized registries therefore
        # bind the same evidence without allocating another unbounded list.
        retained_entity_registry = heapq.nsmallest(
            MAX_EXPAND_SNAPSHOT_ENTITIES,
            entity_registry,
            key=canonical_registry_key,
        )
    else:
        retained_entity_registry = entity_registry

    canonical_unique_records: set[bytes] = set()
    canonical_groups: dict[
        str, list[tuple[bytes | None, frozenset[str]]]
    ] = defaultdict(list)
    canonical_retained_bytes = 0
    canonical_byte_bound_exceeded = False
    for item in retained_entity_registry:
        if not isinstance(item, dict):
            for selector in ordered_selectors:
                entity_selector_complete[selector] = False
                malformed_relevant[selector] += 1
                malformed_unattributable[selector] += 1
                failure_reasons[selector].add(
                    "entity_registry_malformed_relevant_record"
                )
            continue
        canonical, canonical_retained_bytes, bound_exceeded = (
            _bounded_registry_canonical_bytes(
                item,
                retained_bytes=canonical_retained_bytes,
            )
        )
        canonical_byte_bound_exceeded = bool(
            canonical_byte_bound_exceeded or bound_exceeded
        )
        if canonical is not None:
            canonical_unique_records.add(canonical)
        raw_labels = item.get("labels", [])
        if (
            not isinstance(raw_labels, list)
            or len(raw_labels) > MAX_ENTITY_LABELS
            or any(
                not isinstance(label, str)
                or not label
                or len(label) > 255
                for label in raw_labels
            )
        ):
            # An unreadable label collection could contain any admitted label.
            raw_malformed_id = item.get("entity_id")
            malformed_id = (
                raw_malformed_id
                if isinstance(raw_malformed_id, str)
                and valid_entity_id(raw_malformed_id)
                else None
            )
            for selector in ordered_selectors:
                entity_selector_complete[selector] = False
                malformed_relevant[selector] += 1
                if malformed_id is None:
                    malformed_unattributable[selector] += 1
                else:
                    malformed_entity_ids[selector].add(malformed_id)
                failure_reasons[selector].add(
                    "entity_registry_malformed_relevant_record"
                )
            continue
        labels = set(raw_labels)
        raw_entity_id = item.get("entity_id")
        entity_id = (
            raw_entity_id
            if isinstance(raw_entity_id, str)
            and valid_entity_id(raw_entity_id)
            else None
        )
        relevant_selectors = [
            selector
            for selector, label_id in label_ids_by_selector.items()
            if label_id is not None and label_id in labels
        ]
        if entity_id is None:
            for selector in relevant_selectors:
                entity_selector_complete[selector] = False
                malformed_relevant[selector] += 1
                malformed_unattributable[selector] += 1
                failure_reasons[selector].add(
                    "entity_registry_malformed_relevant_record"
                )
            continue
        canonical_groups[entity_id].append((canonical, frozenset(labels)))

    if canonical_byte_bound_exceeded:
        for selector in ordered_selectors:
            entity_selector_complete[selector] = False
            failure_reasons[selector].add(
                "entity_registry_canonical_byte_bound_exceeded"
            )

    for entity_id, records in canonical_groups.items():
        variants = {canonical for canonical, _labels in records}
        labels_union = set().union(
            *(labels for _canonical, labels in records)
        )
        relevant_selectors = [
            selector
            for selector, label_id in label_ids_by_selector.items()
            if label_id is not None and label_id in labels_union
        ]
        for selector in relevant_selectors:
            memberships[selector].add(entity_id)
        if None in variants:
            malformed_count = sum(
                canonical is None for canonical, _labels in records
            )
            for selector in relevant_selectors:
                entity_selector_complete[selector] = False
                malformed_relevant[selector] += malformed_count
                malformed_entity_ids[selector].add(entity_id)
                failure_reasons[selector].add(
                    "entity_registry_malformed_relevant_record"
                )
            continue
        if len(variants) == 1:
            collapsed = max(0, len(records) - 1)
            for selector in relevant_selectors:
                identical_duplicates[selector] += collapsed
            continue
        conflict_count = max(1, len(records) - 1)
        for selector in relevant_selectors:
            entity_selector_complete[selector] = False
            conflicting_duplicates[selector] += conflict_count
            failure_reasons[selector].add(
                "entity_registry_conflicting_duplicate"
            )

    retained: dict[str, tuple[str, ...]] = {}
    fingerprints: dict[str, str] = {}
    selector_authority: dict[str, LabelSelectorAuthorityEvidence] = {}
    selector_complete: dict[str, bool] = {}
    truncated: list[str] = []
    for selector in ordered_selectors:
        ordered = sorted(
            memberships[selector], key=lambda item: item.encode("utf-8")
        )
        if len(ordered) > MAX_LABEL_MEMBERSHIP:
            entity_selector_complete[selector] = False
            failure_reasons[selector].add(
                "label_membership_bound_exceeded"
            )
        selector_complete[selector] = bool(
            label_selector_complete[selector]
            and entity_selector_complete[selector]
            and not selector_bound_exceeded
        )
        lookup_material = {
            "model": LABEL_LOOKUP_MODEL,
            "selector": selector,
            "lookup_mode": label_lookup_resolutions[selector][0],
            "resolved_label_id": label_lookup_resolutions[selector][1],
            "entity_ids": ordered,
            "complete": selector_complete[selector],
        }
        authority_material = {
            **lookup_material,
            "model": LABEL_SELECTOR_AUTHORITY_MODEL,
            "failure_reason_codes": sorted(failure_reasons[selector]),
            "entity_inventory_available": bool(entity_inventory_available),
            "entity_inventory_complete": entity_selector_complete[selector],
            "label_inventory_available": bool(label_inventory_available),
            "label_inventory_complete": label_selector_complete[selector],
            "raw_bound_exceeded": raw_bound_exceeded,
        }
        encoded = json.dumps(
            lookup_material,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        fingerprints[selector] = hashlib.sha256(
            encoded.encode("utf-8")
        ).hexdigest()
        if len(ordered) > MAX_LABEL_MEMBERSHIP:
            truncated.append(selector)
            retained[selector] = tuple(ordered[:MAX_LABEL_MEMBERSHIP])
        else:
            retained[selector] = tuple(ordered)
        authority_fingerprint = hashlib.sha256(
            json.dumps(
                authority_material,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()
        anomaly_material = {
            "model": LABEL_SELECTOR_DIAGNOSTIC_MODEL,
            "selector_fingerprint": _selector_identity_fingerprint(
                selector
            ),
            "raw_entity_record_count": raw_entity_record_count,
            "canonical_unique_record_count": len(
                canonical_unique_records
            ),
            "identical_duplicates_collapsed": identical_duplicates[
                selector
            ],
            "conflicting_duplicate_count": conflicting_duplicates[
                selector
            ],
            "malformed_relevant_record_count": malformed_relevant[
                selector
            ],
            "raw_bound_exceeded": raw_bound_exceeded,
            "canonical_byte_bound_exceeded": (
                canonical_byte_bound_exceeded
            ),
        }
        anomaly_fingerprint = hashlib.sha256(
            json.dumps(
                anomaly_material,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()
        selector_authority[selector] = LabelSelectorAuthorityEvidence(
            selector_fingerprint=(
                _selector_identity_fingerprint(selector) or ""
            ),
            lookup_mode=label_lookup_resolutions[selector][0],
            resolved_label_fingerprint=_selector_identity_fingerprint(
                label_lookup_resolutions[selector][1]
            ),
            complete=selector_complete[selector],
            failure_reason_codes=tuple(
                sorted(failure_reasons[selector])
            ),
            membership_count=len(ordered),
            membership_fingerprint=fingerprints[selector],
            candidate_count=len(ordered),
            candidate_complete=selector_complete[selector],
            entity_inventory_available=bool(entity_inventory_available),
            entity_inventory_complete=entity_selector_complete[selector],
            label_inventory_available=bool(label_inventory_available),
            label_inventory_complete=label_selector_complete[selector],
            raw_entity_record_count=raw_entity_record_count,
            canonical_unique_record_count=len(canonical_unique_records),
            identical_duplicates_collapsed=identical_duplicates[selector],
            conflicting_duplicate_count=conflicting_duplicates[selector],
            malformed_relevant_record_count=malformed_relevant[selector],
            raw_bound_exceeded=raw_bound_exceeded,
            authority_fingerprint=authority_fingerprint,
            anomaly_fingerprint=anomaly_fingerprint,
            malformed_record_entity_ids=tuple(
                sorted(
                    malformed_entity_ids[selector],
                    key=lambda value: value.encode("utf-8"),
                )
            ),
            malformed_unattributable_record_count=(
                malformed_unattributable[selector]
            ),
        )
    complete = bool(
        ordered_selectors
        and all(selector_complete.values())
        and not truncated
    )
    return LabelMembershipEvidence(
        memberships=retained,
        fingerprints=fingerprints,
        truncated=tuple(sorted(truncated)),
        lookup_resolutions=label_lookup_resolutions,
        selector_complete=selector_complete,
        selector_authority=selector_authority,
        complete=complete,
    )
