"""Closed arguments, strict decoding and owned work for dashboard analysis."""

import asyncio
import hashlib
import json
import math
import re
from itertools import accumulate

from ..bulk_executor import run_bulk
from ..clients.ha_mcp_endpoint import OPERATOR_MESSAGES as _ENDPOINT_OPERATOR_MESSAGES
from ..errors import ErrorCode, GovernanceError

_OPERATOR_TEXTS = frozenset(_ENDPOINT_OPERATOR_MESSAGES.values())

MODEL = "dashboard-integrity-v1"
REQUIREMENTS = ("core.dashboard_configuration_read", "core.basic_rest_read",
                "core.non_device_registry_read")
DASHBOARD_BYTES = 2 * 1024 * 1024
# HAMCP-307: an inventory read is decoded by ``parse_inventory``, which keeps
# only the projected keys, so a 10,000-entry registry or state list fits. The
# collection total covers the dashboard and both inventory reads.
INVENTORY_BYTES = 16 * 1024 * 1024
TOTAL_BYTES = 36 * 1024 * 1024
AUTH_BYTES = 65_536
INVENTORY_ENTRIES = 10_000
INVENTORY_NODES = 100_000
INVENTORY_DEPTH = 16
# HAMCP-307: lexical elements ('[', '{' and ',' outside strings) one inventory
# read may hold. Refused before JSON allocates, so the transient decode stays
# below what the 4 MiB cap allowed; 10,000 realistic states are about 520,000.
INVENTORY_ELEMENTS = 1_000_000
# HAMCP-307: the keys an inventory decode keeps. An object with an ``entity_id``
# is a row and keeps its kind's row keys; any other object keeps the envelope
# keys the registry read checks. Every other value is dropped as it is decoded.
INVENTORY_ROW_KEYS = {"registry": frozenset({"entity_id", "disabled_by"}),
                      "states": frozenset({"entity_id", "state"})}
INVENTORY_ENVELOPE_KEYS = frozenset({"id", "type", "success", "result", "error", "code"})
SCAN_NODES = 10_000
SCAN_DEPTH = 32
UNIQUE_REFERENCES = 512
ITEMS = 1024
SCALAR_CHARS = 2000
SNAPSHOT_BYTES = 512 * 1024
SNAPSHOTS = 2
TTL_SECONDS = 300
COLLECTION_SECONDS = 30
READ_SECONDS = 10
PAGE_BYTES = 32 * 1024
ENVELOPE_RESERVE = 4096
PATH = re.compile(r"[a-z0-9_-]{1,256}\Z")
ENTITY = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+\Z")
# HAMCP-430/483: Core keeps no saved document for the auto-generated default
# dashboard. Only that dashboard reports complete with nothing saved.
DEFAULT_PATH = "lovelace"
NO_SAVED_CONFIGURATION = "no_saved_configuration"
NOTHING_SAVED = "none; Home Assistant generates this dashboard from current entities"
CURSOR = re.compile(r"[0-9a-f]{32}:[0-9]{1,4}:[0-9a-f]{64}\Z")
REASONS = frozenset({"invalid_arguments", "invalid_cursor", "snapshot_expired",
    "capacity_busy", "authority_unavailable", "authority_drift", "access_denied",
    "source_unavailable", "malformed_response", "response_limit", "structural_limit",
    "timeout", "output_limit", "identity_mismatch", "hash_mismatch", "source_gate_pending",
    "source_rejected", "upstream_redirect_refused"})


# HAMCP-894: which limit refused a new analysis, with fixed guidance. The
# seconds are a bound on that limit, not a promise that the next call is taken.
CAPACITY_LIMITS = {
    "analysis_running": (
        "One analysis runs at a time. The seconds are the bound on its collection; "
        "building the page can take a little longer. Retry after them."),
    "stored_snapshots": (
        "Two finished reports are kept for paging and are never evicted early. The seconds are "
        "the bound until the first one expires. Retry after them, or continue a kept report with its cursor."),
}


class AnalysisError(GovernanceError):
    """A fixed reason, never provider text, argument values or exception details."""

    def __init__(self, reason, *, operator_remediation=None, limit=None, retry_after=None):
        reason = reason if reason in REASONS else "source_unavailable"
        code = (ErrorCode.INVALID_REQUEST if reason == "invalid_arguments" else
                ErrorCode.INVALID_CURSOR if reason in {"invalid_cursor", "snapshot_expired"} else
                ErrorCode.PROVIDER_UNAVAILABLE if reason.startswith("authority_") else
                # HAMCP-319 section 3.3: the refused redirect keeps the code the
                # analysis surface used for it before and reports its own reason.
                ErrorCode.PROVIDER_UNAVAILABLE if reason == "upstream_redirect_refused" else
                ErrorCode.ANALYSIS_UNAVAILABLE)
        details = {"reason": reason}
        # HAMCP-319 section 3.3: only a fixed ha-mcp endpoint operator constant
        # may ride along (never interpolated, never provider text).
        if operator_remediation is not None and operator_remediation in _OPERATOR_TEXTS:
            details["operator_remediation"] = operator_remediation
        if reason == "capacity_busy" and limit in CAPACITY_LIMITS:
            details.update(limit=limit, retry_after_seconds=max(1, math.ceil(retry_after)),
                           retry_guidance=CAPACITY_LIMITS[limit])
        super().__init__(code, details=details)
        self.reason = reason

    @property
    def retryable(self):
        return self.reason in {"capacity_busy", "timeout", "source_unavailable"}


def validate_arguments(arguments):
    if (type(arguments) is not dict or set(arguments) - {"url_path", "limit", "cursor"}
            or type(arguments.get("url_path")) is not str
            or not PATH.fullmatch(arguments["url_path"])
            or type(arguments.get("limit", 25)) is not int
            or not 1 <= arguments.get("limit", 25) <= 100
            or type(arguments.get("cursor", "")) is not str
            or len(arguments.get("cursor", "")) > 2048
            or (arguments.get("cursor") and not CURSOR.fullmatch(arguments["cursor"]))):
        raise AnalysisError("invalid_arguments")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")


def digest(value):
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def parse(raw, *, maximum=INVENTORY_BYTES, depth=INVENTORY_DEPTH, nodes=INVENTORY_NODES):
    """Bound bytes and lexical nesting before JSON allocates a nested object.

    Byte-bound strings remain ephemeral. Duplicate keys and nonfinite numbers
    are rejected before semantic projection. Node accounting includes keys.
    """
    if type(raw) is not bytes or len(raw) > maximum:
        raise AnalysisError("response_limit")
    nesting, quoted, escaped = 0, False, False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            nesting += 1
            if nesting > depth:
                raise AnalysisError("structural_limit")
        elif byte in (93, 125):
            nesting -= 1
    count = 0

    def pairs(items):
        nonlocal count
        result = {}
        for key, value in items:
            if key in result:
                raise AnalysisError("malformed_response")
            count += 1
            if count > nodes:
                raise AnalysisError("structural_limit")
            result[key] = value
        return result

    def invalid(_):
        raise AnalysisError("malformed_response")

    def finite(value):
        # HAMCP-471: an exponent overflow such as 1e999 never reaches
        # parse_constant; the float parser returns infinity.
        parsed = float(value)
        if not math.isfinite(parsed):
            invalid(value)
        return parsed

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite)
        stack = [value]
        while stack:
            item = stack.pop()
            count += 1
            if count > nodes:
                raise AnalysisError("structural_limit")
            if type(item) in (dict, list):
                if len(item) + len(stack) + count > nodes:
                    raise AnalysisError("structural_limit")
                stack.extend(item.values() if type(item) is dict else item)
            elif type(item) is float:
                if not math.isfinite(item):
                    raise AnalysisError("malformed_response")
        return value
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise AnalysisError("malformed_response") from None


# HAMCP-307: the lexical scan of ``parse_inventory``. It is the state machine
# of ``parse`` run as bounded regular-expression windows, so no window holds
# the interpreter for long and a 16 MiB read scans in C, not byte by byte.
_LEXICAL_WINDOW = 65_536
_OUTSIDE = re.compile(rb'(?:[^"]++|"[^"\\]*+(?:\\.[^"\\]*+)*+")*+', re.DOTALL)
_INSIDE = re.compile(rb'[^"\\]*+(?:\\.[^"\\]*+)*+', re.DOTALL)
_STRING = re.compile(rb'"[^"\\]*+(?:\\.[^"\\]*+)*+"', re.DOTALL)
_LEVELS = bytes.maketrans(b"[]{}", b"\x01\xff\x01\xff")
_NOT_BRACKET = bytes(byte for byte in range(256) if byte not in b"[]{}")
_NOT_ELEMENT = bytes(byte for byte in range(256) if byte not in b"[{,")


def lexical_within(raw, *, depth, elements):
    """Whether nesting and element count outside strings stay within bounds.

    An escape consumes the next byte and an unterminated string runs to the
    end, exactly as in ``parse``; malformed JSON is left to the decoder.
    """
    nesting = peak = count = position = 0
    size, quoted = len(raw), False
    while position < size:
        end = min(position + _LEXICAL_WINDOW, size)
        if quoted:
            position = _INSIDE.match(raw, position, end).end()
            if position < end:
                # A closing quote, or an escape whose byte is in the next window.
                quoted = raw[position] != 34
                position += 1 if not quoted else 2
            continue
        stop = _OUTSIDE.match(raw, position, end).end()
        plain = _STRING.sub(b"", raw[position:stop])
        count += len(plain.translate(None, _NOT_ELEMENT))
        brackets = plain.translate(_LEVELS, _NOT_BRACKET)
        if brackets:
            peak = max(peak, max(accumulate(memoryview(brackets).cast("b"), initial=nesting)))
            nesting += len(brackets) - 2 * brackets.count(255)
        if count > elements or peak > depth:
            return False
        position = stop
        if position < end:
            quoted, position = True, position + 1
    return True


def parse_inventory(raw, kind, *, maximum=INVENTORY_BYTES, depth=INVENTORY_DEPTH,
                    elements=INVENTORY_ELEMENTS, nodes=INVENTORY_NODES):
    """HAMCP-307: decode one inventory read, keeping only the projected keys.

    The byte cap and the lexical depth and element bounds apply before JSON
    allocates. Duplicate keys and nonfinite numbers are refused in every
    object, kept or dropped. The node bound, keys included, counts what is kept.
    """
    if kind not in INVENTORY_ROW_KEYS:
        raise AnalysisError("invalid_arguments")
    if type(raw) is not bytes or len(raw) > maximum:
        raise AnalysisError("response_limit")
    if not lexical_within(raw, depth=depth, elements=elements):
        raise AnalysisError("structural_limit")
    row_keys = INVENTORY_ROW_KEYS[kind]

    def pairs(items):
        seen, kept = set(), {}
        keep = row_keys if any(key == "entity_id" for key, _ in items) else INVENTORY_ENVELOPE_KEYS
        for key, value in items:
            if key in seen:
                raise AnalysisError("malformed_response")
            seen.add(key)
            if key in keep:
                kept[key] = value
        return kept

    def invalid(_):
        raise AnalysisError("malformed_response")

    def finite(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            invalid(value)
        return parsed

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise AnalysisError("malformed_response") from None
    stack, count = [value], 0
    while stack:
        item = stack.pop()
        count += 1 + (len(item) if type(item) is dict else 0)
        if count > nodes:
            raise AnalysisError("structural_limit")
        if type(item) in (dict, list):
            if len(item) + len(stack) + count > nodes:
                raise AnalysisError("structural_limit")
            stack.extend(item.values() if type(item) is dict else item)
    return value


async def worker(function, *args, **kwargs):
    """Drain finite detached work before releasing its capacity on cancellation."""
    task = asyncio.create_task(run_bulk(function, *args, **kwargs))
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
