"""Closed read/serialization contract for on-demand loaded-automation capture."""

import asyncio
import hashlib
import json
import math
import re

from ..bulk_executor import run_bulk
from ..dashboard_analysis.contracts import lexical_within
from ..errors import ErrorCode, GovernanceError
from .models import FINGERPRINT_MODEL, FINGERPRINT_SERIALIZATION
from .validation import NUMBER_SERIALIZATION, LEGACY_EXCLUDED_FIELDS

SCOPE = "loaded_automation_entities-v1"
IDENTITY_METHOD = "supervised_core_registry_lineage-v1"
CAPABILITY = "core.automation_baseline_metadata_read"
REQUIREMENTS = (CAPABILITY, "core.basic_rest_read", "core.basic_websocket_read",
                "core.non_device_registry_read", "core.direct_device_registry_read",
                "core.automation_configuration_read")
COMMANDS = {
    "principal": {"type": "auth/current_user"},
    "entries": {"type": "config_entries/get", "domain": "hassio"},
    "devices": {"type": "config/device_registry/list"},
    "registry": {"type": "config/entity_registry/list"},
}
FENCE_READS = ("principal", "entries", "devices", "states", "registry")
MAX_RECORDS = 1000
MAX_INVENTORY = 20_000
# HAMCP-307: an inventory frame is decoded by ``parse_inventory``, which keeps
# only the projected keys, so 10,000 states or registry rows fit.
FRAME_BYTES = 16 * 1024 * 1024
AUTH_BYTES = 65_536
CONFIG_BYTES = 262_144
TOTAL_BYTES = 32 * 1024 * 1024
MAX_NODES = 100_000
MAX_DEPTH = 64
STRING_BYTES = 16_384
# HAMCP-307: lexical elements ('[', '{' and ',' outside strings) one inventory
# frame may hold, refused before JSON allocates.
INVENTORY_ELEMENTS = 1_000_000
# HAMCP-307: per inventory kind, the key that marks a row and the row keys the
# projector reads. Any other object keeps the envelope keys; every other value
# is dropped as it is decoded.
INVENTORY_KEYS = {
    "devices": ("identifiers", frozenset({"id", "identifiers", "config_entry_id", "parent_device_id"})),
    "states": ("entity_id", frozenset({"entity_id", "state", "attributes", "id"})),
    "registry": ("entity_id", frozenset({"entity_id", "unique_id", "platform", "disabled_by"})),
}
INVENTORY_ENVELOPE_KEYS = frozenset({"id", "type", "success", "result", "error"})
COLLECTION_SECONDS = 45
READ_SECONDS = 5
CONCURRENCY = 4
# HAMCP-248: keepalive frames one websocket read answers or skips before refusing.
CONTROL_FRAMES = 4
# The identity reads of a fence; the remaining fence reads are inventory.
IDENTITY_READS = ("principal", "entries", "devices")
# HAMCP-235 (review 1, R1-M2): the final fence's reserve covers what must
# complete, its identity reads: twice their measured first-fence time, at least
# one read bound and at most the identity reads' own bounds. Configuration reads
# end when the reserve starts; the inventory reads use what remains of the
# collection bound and may degrade the final fence to identity_only.
FINAL_FENCE_RESERVE_MIN = READ_SECONDS
FINAL_FENCE_RESERVE_MAX = len(IDENTITY_READS) * READ_SECONDS
SNAPSHOT_BYTES = 2 * 1024 * 1024
SNAPSHOT_TTL = 600
# HAMCP-228 decision S: a durable bounded store; refuse at capacity, never evict.
STORE_MODEL = "audit-baselines-v1"
STORE_BASELINES = 12
STORE_RETENTION_SECONDS = 180 * 86_400
STORE_INDEX_BYTES = 65_536
QUARANTINE_MAX = 32
PAGE_BYTES = 48_000
ID = re.compile(r"[A-Za-z0-9_.:-]{1,256}\Z")
ENTITY = re.compile(r"automation\.[a-z0-9_]{1,220}\Z")
CURSOR = re.compile(r"[0-9a-f]{32}:[0-9]{1,4}:[0-9a-f]{64}\Z")
CAPTURE_ID = re.compile(r"[0-9a-f]{32}\Z")
REASONS = frozenset({"invalid_arguments", "invalid_cursor", "snapshot_expired", "capacity_busy",
    "authority_unavailable", "authority_drift", "identity_unverified", "identity_drift", "access_denied",
    "source_unavailable", "malformed_response", "response_limit", "structural_limit", "timeout",
    "output_limit", "configuration_unavailable", "configuration_identity_mismatch", "redacted_identity",
    "store_full", "store_unavailable", "baseline_not_found", "baseline_damaged", "resume_inventory_changed",
    "resume_not_needed", "resume_core_changed",
    # HAMCP-248 (review 1, R1-M1): why a capture websocket read got no TEXT
    # frame. Fixed and content-free; never a close code, payload or exception.
    "connection_closed", "transport_error", "unexpected_frame", "protocol_error", "control_frame_limit"})


# HAMCP-235: which stable component a refused resume found changed. Fixed,
# non-secret categories; never an identifier, count or Home Assistant text.
# ``installation_anchor_missing`` (owner decision D4, Josh, 2026-10-28): the
# capture recorded no installation anchor, so its rows cannot be resumed.
RESUME_CHANGES = frozenset({"automation_added", "automation_removed", "mapping_changed",
                            "installation_changed", "installation_anchor_missing",
                            "core_version_changed"})


# Why the store is unavailable, when it is known (HAMCP-226/228 review 2, R2).
STORE_CONDITIONS = frozenset({"namespace_unreadable", "namespace_not_writable", "record_unreadable"})


class CaptureError(GovernanceError):
    def __init__(self, reason, *, oldest_age_seconds=None, store_condition=None, resume_changes=()):
        if reason not in REASONS:
            reason = "source_unavailable"
        code = (ErrorCode.INVALID_REQUEST if reason == "invalid_arguments" else
                ErrorCode.INVALID_CURSOR if reason in {"invalid_cursor", "snapshot_expired"} else
                ErrorCode.PROVIDER_UNAVAILABLE if reason in {"authority_unavailable", "authority_drift"} else
                ErrorCode.ANALYSIS_UNAVAILABLE)
        details = {"reason": reason}
        if reason == "store_full" and type(oldest_age_seconds) is int and oldest_age_seconds >= 0:
            # Only the fixed capacity and the oldest age; never a stored payload.
            details.update(stored_baselines=STORE_BASELINES, oldest_age_seconds=oldest_age_seconds,
                           retention_seconds=STORE_RETENTION_SECONDS)
        if reason == "store_unavailable" and store_condition in STORE_CONDITIONS:
            # Review 2 (R2): the fixed condition, never a path or an OS message.
            details["store_condition"] = store_condition
        changes = sorted(set(resume_changes) & RESUME_CHANGES)
        if reason in {"resume_inventory_changed", "resume_core_changed"} and changes:
            # HAMCP-235: the fixed categories only, sorted; an unlisted value is dropped.
            details["resume_changes"] = changes
        super().__init__(code, details=details)
        self.reason = reason

    @property
    def retryable(self) -> bool:
        # HAMCP-248: a closed connection and a transport error keep the
        # retryability of the ``source_unavailable`` they used to report.
        return self.reason in {"capacity_busy", "timeout", "source_unavailable", "store_unavailable",
                               "connection_closed", "transport_error"}


def validate_arguments(arguments):
    resume = arguments.get("resume_capture_id", "") if type(arguments) is dict else ""
    if (type(arguments) is not dict or set(arguments) - {"limit", "cursor", "resume_capture_id"}
            or type(arguments.get("limit", 25)) is not int or not 1 <= arguments.get("limit", 25) <= 100
            or type(arguments.get("cursor", "")) is not str
            or (arguments.get("cursor") and not CURSOR.fullmatch(arguments["cursor"]))
            or type(resume) is not str or (resume and not CAPTURE_ID.fullmatch(resume))
            or (resume and arguments.get("cursor"))):
        raise CaptureError("invalid_arguments")


# HAMCP-228 compare_automation_baselines: stored/stored or stored/recorded.
COMPARE_KEYS = frozenset({"earlier_capture_id", "later_capture_id", "recorded_fingerprints",
                          "fingerprint_model", "cursor"})
# Review 1 (M2): rows per comparison page, under the page byte bound too.
COMPARE_PAGE_ROWS = 100
MAX_FINGERPRINTS = MAX_RECORDS
FINGERPRINT = re.compile(r"[0-9a-f]{16,64}\Z")


def validate_compare_arguments(arguments):
    """Exact closed compare arguments; the later side is a capture XOR fingerprints."""

    if type(arguments) is not dict or set(arguments) - COMPARE_KEYS:
        raise CaptureError("invalid_arguments")
    earlier = arguments.get("earlier_capture_id")
    later = arguments.get("later_capture_id", "")
    rows = arguments.get("recorded_fingerprints")
    model = arguments.get("fingerprint_model", "")
    cursor = arguments.get("cursor", "")
    if type(cursor) is not str or (cursor and not CURSOR.fullmatch(cursor)):
        raise CaptureError("invalid_arguments")
    if (type(earlier) is not str or not CAPTURE_ID.fullmatch(earlier)
            or type(later) is not str or (later and not CAPTURE_ID.fullmatch(later))
            or type(model) is not str or len(model) > 64):
        raise CaptureError("invalid_arguments")
    if rows is None:
        if not later or model:
            raise CaptureError("invalid_arguments")
        return None
    if (later or type(rows) is not list or len(rows) > MAX_FINGERPRINTS
            or not ID.fullmatch(model)):
        raise CaptureError("invalid_arguments")
    fingerprints = {}
    for row in rows:
        if (type(row) is not dict or set(row) != {"configuration_id", "fingerprint"}
                or type(row["configuration_id"]) is not str or not ID.fullmatch(row["configuration_id"])
                or type(row["fingerprint"]) is not str
                or not row["fingerprint"].startswith("sha256:")
                or not FINGERPRINT.fullmatch(row["fingerprint"][7:])
                or row["configuration_id"] in fingerprints):
            raise CaptureError("invalid_arguments")
        fingerprints[row["configuration_id"]] = row["fingerprint"][7:]
    return fingerprints


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")


def digest(value):
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def bounded(value):
    stack, nodes = [(value, 0)], 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES or depth > MAX_DEPTH:
            raise CaptureError("structural_limit")
        if type(item) is dict:
            if len(item) + nodes + len(stack) > MAX_NODES:
                raise CaptureError("structural_limit")
            for key, child in item.items():
                if type(key) is not str or len(key.encode("utf-8")) > STRING_BYTES:
                    raise CaptureError("structural_limit")
                stack.append((child, depth + 1))
        elif type(item) is list:
            if len(item) + nodes + len(stack) > MAX_NODES:
                raise CaptureError("structural_limit")
            stack.extend((child, depth + 1) for child in item)
        elif type(item) is str:
            if len(item.encode("utf-8")) > STRING_BYTES:
                raise CaptureError("structural_limit")
        elif type(item) is float:
            if not math.isfinite(item):
                raise CaptureError("malformed_response")
        elif item is not None and type(item) not in (bool, int):
            raise CaptureError("malformed_response")
    return value


def parse(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise CaptureError("malformed_response")
            result[key] = value
        return result
    def invalid(_):
        raise CaptureError("malformed_response")
    def finite(value):
        # HAMCP-471: an exponent overflow such as 1e999 never reaches
        # parse_constant; the float parser returns infinity.
        parsed = float(value)
        if not math.isfinite(parsed):
            invalid(value)
        return parsed
    try:
        return bounded(json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite))
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise CaptureError("malformed_response") from None


def parse_inventory(raw, kind):
    """HAMCP-307: decode one inventory frame, keeping only the projected keys.

    The byte cap and the lexical depth and element bounds apply before JSON
    allocates. Duplicate keys and nonfinite numbers are refused in every
    object, kept or dropped; ``bounded`` then checks what is kept.
    """
    if kind not in INVENTORY_KEYS:
        raise CaptureError("invalid_arguments")
    if type(raw) is not bytes or len(raw) > FRAME_BYTES:
        raise CaptureError("response_limit")
    # A container ``bounded`` admits at MAX_DEPTH opens one lexical level more.
    if not lexical_within(raw, depth=MAX_DEPTH + 1, elements=INVENTORY_ELEMENTS):
        raise CaptureError("structural_limit")
    marker, row_keys = INVENTORY_KEYS[kind]

    def pairs(items):
        seen, kept = set(), {}
        keep = row_keys if any(key == marker for key, _ in items) else INVENTORY_ENVELOPE_KEYS
        for key, value in items:
            if key in seen:
                raise CaptureError("malformed_response")
            seen.add(key)
            if key in keep:
                kept[key] = value
        return kept

    def invalid(_):
        raise CaptureError("malformed_response")

    def finite(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            invalid(value)
        return parsed

    try:
        return bounded(json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite))
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise CaptureError("malformed_response") from None


async def worker(function, *args):
    """Drain owned bounded pure work on cancellation; no detached provider work."""
    task = asyncio.create_task(run_bulk(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if task.done() and not task.cancelled():
            task.exception()
        raise


def fingerprint_contract():
    return {"model": FINGERPRINT_MODEL, "algorithm": "sha256", "serialization": FINGERPRINT_SERIALIZATION,
            "input_scope": "configuration_data_object_only", "object_key_order": "lexicographic",
            "array_order": "preserved", "unicode_escaping": "ensure_ascii=true",
            "number_serialization": NUMBER_SERIALIZATION, "non_finite_numbers": "rejected",
            "excluded_fields": list(LEGACY_EXCLUDED_FIELDS), "raw_configuration_persisted": False}


CORE_METADATA_CONTRACT = {
    "commands": list(COMMANDS.values()), "rest": ["GET /states", "GET /config/automation/config/{verified_configuration_id}"],
    "principal_projection": ["is_admin"], "entries_projection": ["entry_id", "domain", "state"],
    "device_projection": ["id", "config_entry_id", "identifiers", "parent_device_id"],
    "scope": SCOPE, "identity": IDENTITY_METHOD, "inventory_is_not_stored_yaml_inventory": True,
    "registry_omission_is_not_absence": True, "rest_states_serialization_failure_refuses_inventory": True, "single_authenticated_ws": True,
    "origin_and_credential": "existing_configured_origin_same_frozen_credential",
    "maximum_records": MAX_RECORDS, "configuration_fingerprint": FINGERPRINT_MODEL,
    "forbidden": ["writes", "fallback", "arbitrary_commands", "raw_config_retention", "secret_retention"],
}
