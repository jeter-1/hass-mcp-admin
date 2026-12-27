"""HAMCP-264: YAML template and script references for the dependency index.

The only reader is the native one over the mounted configuration files
(``search.config_files.native_yaml_config_reader``), made for the
``dependency_index`` purpose, which fixes the readable paths and its own audit
event. A reader made for any other purpose is refused before any read. The
collector makes two reads, ``template`` and ``script``.

- ``!secret`` and ``!env_var`` are never resolved and ``secrets.yaml`` is never
  opened. Their reference markers are replaced by a constant before
  extraction, and only a count is kept: no reference name is emitted, logged,
  audited or hashed.
- HAMCP-749: the reader returns each domain as Core 2026.12.2 loads it:
  includes followed inside the mount (``scripts.yaml`` among them), packages
  merged by the domain's own rule, and labeled top-level keys
  (``template x:``, ``script x:``) read. Anything the reader could not read
  (an include outside the mount, an unreadable file, a merge Core would
  refuse) makes the row partial, never absent; a row with no gap is complete.
- HAMCP-580 (D54, ruling E3a): a UI template helper is read from the stored
  config-entry options file (``native_reads.options_reader``), never through an
  options flow, and built by Core's rule (``ui_template_helpers``). It shares
  the template source cap. The read is made once, in a worker thread, only
  when a helper exists and the YAML template read succeeded. A helper that
  cannot be read, or a run with no options reader, is counted and keeps the
  template row partial.

The result joins the HAMCP-227 diagnostic partition: it never enters the
governance-bound snapshot findings or fingerprint.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
import hashlib
import json
import re
import threading
import time
from typing import Any, Callable

from ..bulk_executor import run_bulk
from ..recorder_settings.projection import gateway_envelope
from ..native_reads.options_reader import OptionsRead
from ..search.config_files import NATIVE_YAML_PROVIDER
from .extraction import (
    MAX_SERVICE_REFERENCES,
    _bounded,
    extract_document_with_obligations,
    extract_service_references,
    extract_target_steps,
)
from .models import (
    DependencyFinding, ServiceReference, ServiceReferences, SourceCoverageItem, TargetStep,
)
from .ui_template_helpers import registry_helpers, ui_helper_documents

READER_PURPOSE = "dependency_index"
YAML_PROVIDER = NATIVE_YAML_PROVIDER
TEMPLATE_PATH = "template"
SCRIPT_PATH = "script"
MAX_YAML_TEMPLATE_SOURCES = 1_000
MAX_YAML_SCRIPT_SOURCES = 1_000
MAX_YAML_FINDINGS = 10_000
YAML_READ_SECONDS = 5.0
YAML_PHASE_SECONDS = 15.0
REFERENCE_WITHHELD = "<reference_withheld>"
# Core 2026.11.0 ``template/config.py`` CONFIG_SECTION_SCHEMA platform keys.
TEMPLATE_PLATFORM_KEYS = (
    "alarm_control_panel", "binary_sensor", "button", "climate", "cover",
    "device_tracker", "event", "fan", "image", "light", "lock", "media_player",
    "number", "select", "sensor", "switch", "update", "vacuum", "water_heater",
    "weather",
)
# Legacy slug-keyed mappings still accepted in a modern section.
TEMPLATE_LEGACY_KEYS = ("binary_sensors", "sensors")
# The platform a legacy key's entities belong to (HAMCP-580 R1-01).
TEMPLATE_LEGACY_PLATFORMS = {"binary_sensors": "binary_sensor", "sensors": "sensor"}
# The platform of a ``use_blueprint`` section, whose entity and script fields
# come from a blueprint that is not expanded: its scripts are a named service gap.
TEMPLATE_BLUEPRINT_PLATFORM = "use_blueprint"
TEMPLATE_SHARED_KEYS = (
    "trigger_variables", "triggers", "trigger", "conditions", "condition",
    "actions", "action", "variables",
)
SCOPE_WARNINGS = {
    "template": ("Template entities are read as Core loads them: configuration.yaml, its "
                 "includes inside the configuration mount, packages and labeled "
                 "'template <label>:' keys. UI template helpers are read from stored entry "
                 "options, never an options flow."),
    "script": ("Scripts are read as Core loads them: configuration.yaml, scripts.yaml and "
               "other includes inside the configuration mount, packages and labeled "
               "'script <label>:' keys."),
}
UI_HELPER_WARNING = (
    "{count} UI template helper{plural} in the entity registry; a helper's configuration "
    "is read only from the stored config-entry options file, never an options flow."
)
TEMPLATE_COUNT_WARNING = (
    "{count} template-platform entity registry entr{suffix} observed; this is a lower "
    "bound, because YAML template entities without a unique_id are not in the registry."
)
UNAVAILABLE_WARNINGS = {
    "yaml_reader_not_admitted": (
        "The dependency_index YAML reader is not admitted (for example ha-mcp without "
        "its filesystem tools, where ha_config_get_yaml is not offered); no YAML "
        "configuration was read."
    ),
    "yaml_reader_purpose_mismatch": (
        "The supplied YAML reader was not captured for the dependency_index purpose; "
        "it was not used."
    ),
    "provider_authority_changed": (
        "YAML reader authority changed; cached YAML evidence is withheld."
    ),
}
# HAMCP-806(a): the closed source-level keys a script envelope maps to. A
# package name, include path or limitation text never becomes a key.
SCRIPT_ENVELOPE_GAPS = (
    "script_include_not_followed", "script_value_truncated",
    "script_yaml_package_merge_conflict", "script_yaml_path_through_list",
    "script_yaml_section_not_mergeable", "script_yaml_redacted_fields",
    "script_yaml_file_not_read", "script_yaml_read_partial_other",
)
SCRIPT_SOURCE_LEVEL_WARNING = "script_yaml_* gaps are source-level, not attributed to any script."
# HAMCP-806(b): the bound on a dynamic location's template text before it is digested.
DYNAMIC_EXCERPT_LIMIT = 240
_SCRIPT_KEY = re.compile(r"[a-z0-9_]{1,128}\Z", re.ASCII)
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,64}\Z", re.ASCII)
_REFERENCE_TEXT = re.compile(r"\s*!(?:secret|env_var)\b", re.IGNORECASE)
_PATH_STEP = re.compile(r"\.([^.\[\]]+)|\[(\d+)\]")
_MISSING = object()


@dataclass(frozen=True)
class YamlSources:
    """YAML template and script evidence, with one coverage row each."""

    findings: tuple[DependencyFinding, ...]
    template_coverage: SourceCoverageItem
    script_coverage: SourceCoverageItem
    fingerprint: str
    authority_current: Callable[[], bool] | None = None
    # (source_type, source_id, source_entity_id, reason_code) per bounded source.
    terminals: tuple[tuple[str, str, str | None, str], ...] = ()
    script_ids: tuple[str, ...] = ()
    profile: dict[str, Any] = field(default_factory=dict, compare=False)
    # HAMCP-579: the service names the YAML template and script documents call.
    service_references: ServiceReferences | None = field(default=None, compare=False, repr=False)
    # HAMCP-619: the device, area, floor and label targets those documents call.
    target_steps: tuple[TargetStep, ...] = field(default=(), compare=False, repr=False)
    target_gaps: dict[str, int] = field(default_factory=dict, compare=False, repr=False)
    # HAMCP-806(b): (script key, dynamic location count, sorted digests,
    # distinct path count) per analysed YAML script. Counts and digests only: no text, no path. It
    # enters no fingerprint and no profile.
    script_dynamic: tuple[tuple[str, int, tuple[str, ...], int], ...] = field(
        default=(), compare=False, repr=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def withhold_references(value: Any, counter: Counter) -> Any:
    """``value`` with every secret or env reference replaced by a constant."""

    if type(value) is dict:
        if "secret_ref" in value or "env_var_ref" in value:
            counter["references_withheld"] += 1
            return REFERENCE_WITHHELD
        return {key: withhold_references(child, counter) for key, child in value.items()}
    if type(value) is list:
        return [withhold_references(child, counter) for child in value]
    if isinstance(value, str) and _REFERENCE_TEXT.match(value):
        counter["references_withheld"] += 1
        return REFERENCE_WITHHELD
    return value


def _is_include(value: Any) -> bool:
    return isinstance(value, str) and value.lstrip().lower().startswith("!include")


def _envelope_gaps(envelope: dict, path: str, gaps: Counter) -> None:
    """Count the reader's partial reasons without emitting include paths."""

    for item in envelope["limitations"]:
        if not isinstance(item, str):
            continue
        if item.startswith(("include_not_followed", "include_not_read")):
            gaps[f"{path}_include_not_followed"] += 1
        elif item.startswith(("value_truncated:", "value_depth_limited:", "strings_truncated:")):
            gaps[f"{path}_value_truncated"] += 1
    if envelope["completeness"] != "complete" and not gaps:
        gaps[f"{path}_read_partial"] += 1


def _script_envelope_gaps(envelope: dict, gaps: Counter) -> None:
    """HAMCP-806(a): a script envelope's partial causes as closed source-level keys.

    Only a partial envelope has a gap: a complete merge's informational
    limitations (an inferred package shape, a duplicate object id Core skips)
    are not causes. Unknown or unmatched causes are ``_read_partial_other``.
    """

    if envelope["completeness"] == "complete":
        return
    found: Counter = Counter()
    for item in envelope["limitations"]:
        if not isinstance(item, str):
            continue
        if item.startswith(("include_not_followed", "include_not_read")):
            found["script_include_not_followed"] += 1
        elif item.startswith(("value_truncated:", "value_depth_limited:", "strings_truncated:")):
            found["script_value_truncated"] += 1
        elif item.startswith("package_merge_") and item != "package_merge_shape_inferred":
            found["script_yaml_package_merge_conflict"] += 1
        elif item == "path_through_list_unsupported":
            found["script_yaml_path_through_list"] += 1
        elif item == "script_section_not_mergeable":
            found["script_yaml_section_not_mergeable"] += 1
        elif item not in ("package_merge_shape_inferred", "script_duplicate_object_id_skipped"):
            found["script_yaml_read_partial_other"] += 1
    redaction = envelope.get("redaction")
    if isinstance(redaction, dict) and isinstance(redaction.get("redacted_field_count"), int) \
            and redaction["redacted_field_count"] > 0:
        found["script_yaml_redacted_fields"] += 1
    not_read = envelope.get("not_read")
    if (isinstance(not_read, list) and {"outside_mount", "unreadable"} & set(not_read)
            and not found["script_include_not_followed"]):
        found["script_yaml_file_not_read"] += 1
    if not +found:
        found["script_yaml_read_partial_other"] += 1
    gaps.update(found)


def _at_path(config: Any, path: str) -> Any:
    """The value at an extraction ``config_path`` (``$.a[0].b``), else ``_MISSING``."""

    if not path.startswith("$"):
        return _MISSING
    value, position = config, 1
    while position < len(path):
        match = _PATH_STEP.match(path, position)
        if match is None:
            return _MISSING
        key, index = match.groups()
        if key is not None:
            if type(value) is not dict or key not in value:
                return _MISSING
            value = value[key]
        else:
            if type(value) is not list or int(index) >= len(value):
                return _MISSING
            value = value[int(index)]
        position = match.end()
    return value


def _dynamic_entry(source_id: str, config: dict, unresolved: Any,
                   secret: str) -> tuple[str, int, tuple[str, ...], int]:
    """HAMCP-806(b): one script's dynamic references and template digests.

    Returns the reference count, one digest per reference and the number of
    distinct configuration paths holding them (HAMCP-854: two references at one
    path are one location). A location's digest is of its bounded template text.
    A location whose text
    is not shown whole (no string at its path, cut, redacted or screened) gets
    a digest of its own location, so distinct templates are an upper bound.
    """

    digests = []
    paths = set()
    for item in unresolved:
        path = str(item.config_path)
        paths.add(path)
        value = _at_path(config, path)
        text = value if isinstance(value, str) else None
        shown = _bounded(text, DYNAMIC_EXCERPT_LIMIT, secret) if text is not None else None
        key = ["template", text] if shown is not None and shown == text else ["location", source_id, path]
        digests.append(_digest(key))
    return source_id, len(digests), tuple(sorted(digests)), len(paths)


def unavailable_rows(
    reason: str, *, ui_helpers: int = 0, registry_templates: int | None = None,
    duration_ms: float = 0.0,
) -> tuple[SourceCoverageItem, SourceCoverageItem]:
    """Template and YAML script rows when nothing could be read."""

    warning = UNAVAILABLE_WARNINGS.get(reason, f"YAML configuration read unavailable: {reason}.")
    template_warnings = [warning, *_template_registry_warnings(ui_helpers, registry_templates)]
    policy = f"dependency_index YAML reader unavailable ({reason}); no YAML configuration read; no fallback"
    return (
        SourceCoverageItem(
            "template", "none", "template_configuration", "unavailable", 0, 0,
            template_warnings, duration_ms, policy=policy,
            obligation_ledger_completeness="unavailable",
        ),
        SourceCoverageItem(
            "script", "none", "script_yaml_configuration", "unavailable", 0, 0,
            [warning], duration_ms, policy=policy,
            obligation_ledger_completeness="unavailable",
        ),
    )


def _template_registry_warnings(ui_helpers: int, registry_templates: int | None) -> list[str]:
    warnings = []
    if ui_helpers:
        warnings.append(UI_HELPER_WARNING.format(count=ui_helpers, plural="" if ui_helpers == 1 else "s"))
    if registry_templates is not None:
        warnings.append(TEMPLATE_COUNT_WARNING.format(
            count=registry_templates, suffix="y" if registry_templates == 1 else "ies",
        ))
    return warnings


def _registry_maps(registry: list) -> tuple[dict[str, list[str]], dict[str, list[str]], int, int]:
    """YAML template and script unique-id maps, UI helper count, template count."""

    templates: dict[str, list[str]] = {}
    scripts: dict[str, list[str]] = {}
    ui_helpers = 0
    template_rows = 0
    for row in registry:
        if not isinstance(row, dict):
            continue
        entity, unique, platform = row.get("entity_id"), row.get("unique_id"), row.get("platform")
        if platform == "template":
            template_rows += 1
            if row.get("config_entry_id"):
                ui_helpers += 1
                continue
        if not isinstance(entity, str) or not isinstance(unique, str):
            continue
        if platform == "template" and not row.get("config_entry_id"):
            templates.setdefault(unique, []).append(entity)
        elif platform == "script" and entity.startswith("script."):
            scripts.setdefault(unique, []).append(entity)
    return templates, scripts, ui_helpers, template_rows


def _single(mapping: dict[str, list[str]], key: Any, enabled: bool) -> str | None:
    if not enabled or not isinstance(key, str):
        return None
    matches = mapping.get(key, [])
    return matches[0] if len(matches) == 1 else None


def _template_documents(
    value: Any, origin: str, gaps: Counter,
) -> list[tuple[str, dict, Any, str | None, str | None]]:
    """(source_id, config, registry unique id, name, platform) per template document.

    The platform is None for a section's shared document, whose action list is
    its only script, and ``TEMPLATE_BLUEPRINT_PLATFORM`` for a blueprint section.
    """

    if value is None:
        return []
    if _is_include(value):
        gaps["template_include_not_followed"] += 1
        return []
    sections = value if isinstance(value, list) else [value]
    documents = []
    for index, section in enumerate(sections):
        if _is_include(section):
            gaps["template_include_not_followed"] += 1
            continue
        if not isinstance(section, dict):
            gaps["template_section_invalid"] += 1
            continue
        # ``template[0].sensor[2]`` in configuration.yaml, ``packages.<name>.template[0]...``.
        prefix = f"{origin}.template[{index}]" if origin else f"template[{index}]"
        if "use_blueprint" in section:
            gaps["template_blueprint_not_expanded"] += 1
            documents.append((prefix, section, None, None, TEMPLATE_BLUEPRINT_PLATFORM))
            continue
        shared = {key: section[key] for key in TEMPLATE_SHARED_KEYS if key in section}
        if shared:
            documents.append((prefix, shared, None, None, None))
        section_uid = section.get("unique_id") if isinstance(section.get("unique_id"), str) else None
        for platform in (*TEMPLATE_PLATFORM_KEYS, *TEMPLATE_LEGACY_KEYS):
            if platform not in section:
                continue
            entries = section[platform]
            if _is_include(entries):
                gaps["template_include_not_followed"] += 1
                continue
            if platform in TEMPLATE_LEGACY_KEYS:
                if not isinstance(entries, dict):
                    gaps["template_entity_invalid"] += 1
                    continue
                items = [
                    (f"{platform}.{slug}" if isinstance(slug, str) and _LABEL.fullmatch(slug)
                     else f"{platform}[{position}]", entry)
                    for position, (slug, entry) in enumerate(entries.items())
                ]
            else:
                listed = entries if isinstance(entries, list) else [entries]
                items = [(f"{platform}[{position}]", entry) for position, entry in enumerate(listed)]
            for label, entry in items:
                if not isinstance(entry, dict):
                    gaps["template_include_not_followed" if _is_include(entry) else "template_entity_invalid"] += 1
                    continue
                uid = entry.get("unique_id") if isinstance(entry.get("unique_id"), str) else None
                registry_uid = (f"{section_uid}-{uid}" if section_uid and uid else uid)
                name = entry.get("name") if isinstance(entry.get("name"), str) else None
                if name is not None and ("{{" in name or "{%" in name):
                    name = None
                documents.append((
                    f"{prefix}.{label}", entry, registry_uid, name,
                    TEMPLATE_LEGACY_PLATFORMS.get(platform, platform),
                ))
    return documents


def _script_documents(value: Any, gaps: Counter) -> list[tuple[str, dict]]:
    if value is None:
        return []
    if _is_include(value):
        gaps["script_include_not_followed"] += 1
        return []
    if not isinstance(value, dict):
        gaps["script_section_invalid"] += 1
        return []
    documents = []
    for key, config in value.items():
        if not isinstance(key, str) or not _SCRIPT_KEY.fullmatch(key):
            gaps["script_key_invalid_or_withheld"] += 1
            continue
        if _is_include(config):
            gaps["script_include_not_followed"] += 1
            continue
        if not isinstance(config, dict) or (
            not isinstance(config.get("sequence"), list) and not isinstance(config.get("use_blueprint"), dict)
        ):
            gaps["script_configuration_invalid"] += 1
            continue
        if isinstance(config.get("use_blueprint"), dict):
            gaps["script_blueprint_not_expanded"] += 1
        documents.append((key, config))
    return documents


async def _read_options(options_reader: Callable[[], Any], timeout: float,
                        abandoned: Counter | None = None) -> OptionsRead:
    """The stored config-entry options read (HAMCP-580): blocking, so in a worker
    thread, as ``search.engine._read_options``. It never raises; a timeout, an
    exception or a result of another type is a failed read with a closed cause.
    A spent deadline is a timeout that never starts the read; the early return
    keeps that from resting on ``wait_for`` internals.

    A timeout cannot stop a read that already started: its thread keeps a bulk
    slot until the read returns. Each one is counted in ``abandoned`` (HAMCP-801
    S2), so the profile discloses it; a read still queued is cancelled, not
    counted. A worker that claims the job after the timeout never starts the
    read (R1-07). Cancellation from outside abandons the job the same way, and
    is re-raised (HAMCP-837)."""

    if timeout <= 0:
        return OptionsRead("failed", "timeout", None, None, None, {}, 0)
    state_lock = threading.Lock()
    state = {"started": False, "timed_out": False}

    def call() -> Any:
        with state_lock:
            if state["timed_out"]:
                return None
            state["started"] = True
        return options_reader()

    def abandon() -> None:
        with state_lock:
            state["timed_out"] = True
            started = state["started"]
        if abandoned is not None and started:
            abandoned["options_reads_abandoned"] += 1

    try:
        result = await asyncio.wait_for(run_bulk(call), timeout)
    except asyncio.CancelledError:
        abandon()
        raise
    except asyncio.TimeoutError:
        abandon()
        return OptionsRead("failed", "timeout", None, None, None, {}, 0)
    except Exception:  # noqa: BLE001 - fail closed; exception text never enters the report.
        return OptionsRead("failed", "read_failed", None, None, None, {}, 0)
    if type(result) is not OptionsRead:
        return OptionsRead("failed", "read_failed", None, None, None, {}, 0)
    return result


async def collect_yaml_sources(
    reader: Any, registry: list, *, registry_complete: bool, secret: str,
    clock: Callable[[], float] = time.monotonic,
    options_reader: Callable[[], Any] | None = None,
) -> YamlSources:
    """Read and analyse YAML template and script definitions (at most two reads),
    and the UI template helpers from one stored-options read (HAMCP-580)."""

    started = clock()
    templates_by_uid, scripts_by_uid, ui_helpers, template_rows = _registry_maps(registry)
    if reader is None or getattr(reader, "purpose", None) != READER_PURPOSE:
        reason = "yaml_reader_not_admitted" if reader is None else "yaml_reader_purpose_mismatch"
        template_row, script_row = unavailable_rows(
            reason, ui_helpers=ui_helpers, registry_templates=template_rows,
        )
        return YamlSources((), template_row, script_row, _digest(["yaml_unavailable", reason]),
                           profile={"read_attempts": 0, "read_time_ms": 0.0, "reason": reason})

    current = reader.current
    deadline = started + YAML_PHASE_SECONDS
    reads = 0
    read_time = 0.0
    lost_authority = False
    abandoned: Counter = Counter()

    def is_current() -> bool:
        try:
            return bool(current())
        except Exception:
            return False

    async def read(path: str) -> tuple[dict | None, str | None]:
        nonlocal reads, read_time, lost_authority
        if not is_current():
            lost_authority = True
            return None, "provider_authority_changed"
        remaining = deadline - clock()
        if remaining <= 0:
            return None, "yaml_phase_deadline"
        reads += 1
        began = time.monotonic()
        try:
            result = await asyncio.wait_for(reader.read(path), min(YAML_READ_SECONDS, remaining))
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            return None, "timeout"
        except Exception:
            # Exception text and provider values never enter the report.
            return None, "yaml_read_failed"
        finally:
            read_time += (time.monotonic() - began) * 1000
        if not is_current():
            lost_authority = True
            return None, "provider_authority_changed"
        return gateway_envelope(result, path)

    # Withheld references are counted per row: a withheld value may hide a
    # reference, so it keeps that row partial (HAMCP-749).
    withheld = {TEMPLATE_PATH: Counter(), SCRIPT_PATH: Counter()}
    template_gaps: Counter = Counter()
    script_gaps: Counter = Counter()
    template_env, template_failure = await read(TEMPLATE_PATH)
    script_env, script_failure = await read(SCRIPT_PATH)
    if lost_authority:
        template_row, script_row = unavailable_rows(
            "provider_authority_changed", ui_helpers=ui_helpers, registry_templates=template_rows,
            duration_ms=(clock() - started) * 1000,
        )
        return YamlSources((), template_row, script_row,
                           _digest(["yaml_unavailable", "provider_authority_changed"]),
                           profile={"read_attempts": reads, "read_time_ms": read_time,
                                    "reason": "provider_authority_changed"})

    # HAMCP-580: UI template helpers, read only when one exists and the template
    # read succeeded (a failed template row is unavailable whatever they hold).
    ui_documents = []
    if ui_helpers:
        if options_reader is None or template_failure is not None:
            template_gaps["ui_template_helpers_not_read"] += ui_helpers
        else:
            options_read = await _read_options(
                options_reader, min(YAML_READ_SECONDS, deadline - clock()), abandoned)
            helpers, invalid = registry_helpers(registry)
            if invalid:
                template_gaps["ui_template_helper_entry_id_invalid"] += invalid
            ui_documents = ui_helper_documents(
                options_read, helpers, registry_complete=registry_complete,
                reference_withheld=REFERENCE_WITHHELD, gaps=template_gaps,
            )
            del options_read, helpers

    # Extraction is CPU work of about 1 ms per source, up to the per-source caps
    # (2,000 sources), so it runs in a worker thread, not on the event loop
    # (HAMCP-749, the 2.17 load rule). It touches only this call's locals.
    def analyse_all(template_env: dict | None, script_env: dict | None) -> tuple:
        template_docs: list[tuple[str, dict, Any, str | None, str | None]] = []
        script_docs: list[tuple[str, dict]] = []
        if template_env is not None:
            _envelope_gaps(template_env, TEMPLATE_PATH, template_gaps)
            if template_env["found"]:
                template_docs.extend(_template_documents(
                    withhold_references(template_env["value"], withheld[TEMPLATE_PATH]), "", template_gaps,
                ))
        if script_env is not None:
            _script_envelope_gaps(script_env, script_gaps)
            if script_env["found"]:
                script_docs.extend(_script_documents(withhold_references(script_env["value"], withheld[SCRIPT_PATH]), script_gaps))

        findings: list[DependencyFinding] = []
        terminals: list[tuple[str, str, str | None, str]] = []
        documents: list[tuple[str, str, str]] = []
        findings_bounded = False
        service_refs: list[ServiceReference] = []
        service_gaps: Counter = Counter()
        service_documents: Counter = Counter()
        target_steps: list[TargetStep] = []
        target_gaps: Counter = Counter()
        script_unresolved: dict[str, Any] = {}

        def analyse(source_type: str, source_id: str, config: dict, entity: str | None,
                    name: str | None, gaps: Counter, platform: str | None = None) -> None:
            nonlocal findings_bounded
            if platform == TEMPLATE_BLUEPRINT_PLATFORM:
                service_gaps["service_reference_template_blueprint_not_walked"] += 1
                target_gaps["target_reference_template_blueprint_not_walked"] += 1
                platform = None
            try:
                extracted, unresolved, obligations = extract_document_with_obligations(
                    source_type=source_type, source_id=source_id, config=config,
                    source_entity_id=entity, source_name=name, secret=secret,
                )
            except Exception:
                gaps[f"{source_type}_extraction_failed"] += 1
                return
            refs, ref_gaps = extract_service_references(
                config, source_type=source_type, source_id=source_id, source_entity_id=entity,
                template_platform=platform,
            )
            room = MAX_SERVICE_REFERENCES - len(service_refs)
            service_refs.extend(refs[:room])
            if len(refs) > room:
                service_gaps["service_reference_limit_exceeded"] += len(refs) - room
            service_gaps.update(ref_gaps)
            steps, step_gaps = extract_target_steps(
                config, source_type=source_type, source_id=source_id, source_entity_id=entity,
                source_name=name, origin="yaml", template_platform=platform,
            )
            target_steps.extend(steps)
            target_gaps.update(step_gaps)
            if source_type != "script" or isinstance(config.get("sequence"), list):
                service_documents[source_type] += 1
            documents.append((source_type, source_id, _digest(config)))
            if source_type == "script":
                script_unresolved[source_id] = unresolved
            if unresolved:
                gaps[f"{source_type}_dynamic_reference_unresolved"] += len(unresolved)
            failures = sorted({str(item.reason_code) for item in obligations
                               if item.outcome == "coverage_failure"})
            if failures:
                gaps[f"{source_type}_extraction_coverage_failure"] += 1
                terminals.extend((source_type, source_id, entity, reason) for reason in failures)
            for item in extracted:
                if len(findings) >= MAX_YAML_FINDINGS:
                    findings_bounded = True
                    break
                findings.append(item)

        # YAML documents first, then UI helpers, under one cap (HAMCP-580).
        template_sources = [
            (source_id, config, _single(templates_by_uid, uid, registry_complete), name, platform)
            for source_id, config, uid, name, platform in template_docs
        ] + [(item.source_id, item.config, item.entity_id, item.name, item.template_type)
             for item in ui_documents]
        if len(template_sources) > MAX_YAML_TEMPLATE_SOURCES:
            template_gaps["yaml_template_source_limit_exceeded"] += 1
            terminals.append(("template", "dependency_provider", None, "yaml_template_source_limit_exceeded"))
        for source_id, config, entity, name, platform in template_sources[:MAX_YAML_TEMPLATE_SOURCES]:
            analyse("template", source_id, config, entity, name, template_gaps, platform)
        seen: set[str] = set()
        script_ids: list[str] = []
        script_dynamic = []
        unique_scripts = []
        for key, config in script_docs:
            if key in seen:
                script_gaps["script_duplicate_key"] += 1
                continue
            seen.add(key)
            unique_scripts.append((key, config))
        if len(unique_scripts) > MAX_YAML_SCRIPT_SOURCES:
            script_gaps["yaml_script_source_limit_exceeded"] += 1
            terminals.append(("script", "dependency_provider", None, "yaml_script_source_limit_exceeded"))
        for key, config in unique_scripts[:MAX_YAML_SCRIPT_SOURCES]:
            entity = _single(scripts_by_uid, key, registry_complete)
            alias = config.get("alias") if isinstance(config.get("alias"), str) else None
            analyse("script", key, config, entity, alias, script_gaps)
            script_ids.append(key)
            script_dynamic.append(_dynamic_entry(key, config, script_unresolved.get(key, ()), secret))
        if findings_bounded:
            for source_type, gaps in (("template", template_gaps), ("script", script_gaps)):
                gaps["yaml_finding_limit_exceeded"] += 1
                terminals.append((source_type, "dependency_provider", None, "yaml_finding_limit_exceeded"))
        return (findings, terminals, documents, service_refs, service_gaps,
                service_documents, script_ids, len(template_sources), target_steps, target_gaps,
                script_dynamic)

    (findings, terminals, documents, service_refs, service_gaps, service_documents,
     script_ids, template_count, target_steps, target_gaps, script_dynamic) = await run_bulk(
        analyse_all, template_env, script_env)
    del template_env, script_env
    if not registry_complete:
        template_gaps["entity_registry_incomplete"] += 1
        script_gaps["entity_registry_incomplete"] += 1
    findings.sort(key=lambda item: item.evidence_id)
    duration = (clock() - started) * 1000
    policy = (f"{reader.provenance}; purpose {READER_PURPOSE}; template and script as Core "
              "loads them, inside the configuration mount; !secret and !env_var never "
              "resolved; no fallback")

    def row(source_type: str, env_failure: str | None, gaps: Counter,
            extra: list[str]) -> SourceCoverageItem:
        count = sum(1 for item in findings if item.source_type == source_type)
        references = withheld[source_type]["references_withheld"]
        if env_failure is not None:
            completeness = "unavailable"
            gaps[f"{source_type}_read_{env_failure}"] += 1
        else:
            completeness = "partial" if gaps or references else "complete"
        warnings = [
            *([f"{source_type} read failed: {env_failure}"] if env_failure else []),
            SCOPE_WARNINGS[source_type],
            *extra,
            *(f"{key}: {value}" for key, value in sorted(gaps.items())),
        ]
        if references:
            warnings.append(f"secret_or_env_references_withheld: {references}")
        return SourceCoverageItem(
            source_type, YAML_PROVIDER if env_failure is None else "none",
            "template_configuration" if source_type == "template" else "script_yaml_configuration",
            completeness, evidence_count=count if env_failure is None else 0,
            failed_item_count=sum(gaps.values()), warnings=warnings, duration_ms=duration,
            policy=policy, obligation_ledger_completeness="unavailable",
        )

    template_row = row("template", template_failure, template_gaps,
                       _template_registry_warnings(ui_helpers, template_rows))
    script_row = row("script", script_failure, script_gaps, [
        SCRIPT_SOURCE_LEVEL_WARNING] if any(key.startswith("script_yaml_") for key in script_gaps) else [])
    if template_failure is not None:
        findings = [item for item in findings if item.source_type != "template"]
    if script_failure is not None:
        findings = [item for item in findings if item.source_type != "script"]
        script_ids = []
        script_dynamic = []
    return YamlSources(
        tuple(findings), template_row, script_row,
        _digest([sorted(documents), [item.evidence_id for item in findings],
                 [(r.source_type, r.completeness, r.failed_item_count) for r in (template_row, script_row)]]),
        current,
        tuple(sorted(set(terminals), key=lambda item: (item[0], item[1], item[2] or "", item[3]))),
        tuple(script_ids),
        {"read_attempts": reads, "read_time_ms": round(read_time, 3),
         "template_sources": min(template_count, MAX_YAML_TEMPLATE_SOURCES),
         "script_sources": len(script_ids), "ui_template_helpers": ui_helpers,
         "ui_template_helpers_read": len(ui_documents),
         "options_reads_abandoned": abandoned["options_reads_abandoned"],
         "references_withheld": sum(item["references_withheld"] for item in withheld.values())},
        ServiceReferences(tuple(service_refs), dict(service_documents), dict(service_gaps)),
        tuple(target_steps), dict(target_gaps),
        tuple(script_dynamic),
    )
