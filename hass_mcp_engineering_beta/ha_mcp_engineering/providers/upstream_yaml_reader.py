"""HAMCP-162 YAML configuration reader (``ha_config_get_yaml``).

One public tool reads one mapping-key path of ``configuration.yaml`` through
the reviewed upstream ``ha_config_get_yaml``. Everything else is refused
before dispatch with zero upstream calls. Engineering builds the upstream
arguments itself (the ``file`` value is a constant), validates the response
identity, bounds the parsed value, and redacts it with the full key path
before the shared sanitizer runs (design layers L1-L5). Every other
client-visible field passes the same final sanitizer pass (H1).

H4: :func:`screen` is the single entry point every string the reader can
emit passes, in every output position (:data:`OUTPUT_POSITIONS`): values,
list items, keys at every level, reference names, key paths, limitations,
the redaction summary and every gateway response field. It applies the
complete rule set on every form of the text, with no skip for
already-canonical text. The rules register themselves in
:data:`SCANNER_REGISTRY`, which is the execution path itself, so the rules
that run and the rules a test can enumerate are one list (M1). The only position difference is the
owner-accepted D12 residual: a value or list item is not judged by key_text.

The upstream tool is an *optional reviewed tool*: it is admitted only for
exact versions listed in :data:`OPTIONAL_DISPOSITIONS` whose complete runtime
descriptor matches the D1-captured binding. It never joins the stock policy
or the stock catalog accounting, so its absence or drift never quarantines a
stock read.

HAMCP-319 (design section 6.4): on 9.1.0 the reader also asks for the raw
subtree text, used only as transient input to a bounded, constructor-free tag
scan (:func:`scan_tags`). The text is deleted from both response channels
before the agreement checks and is never returned, logged or audited. The
read contract (arguments, accepted match keys, tag scan) is selected by the
route entry's version-bound adapter token (:data:`YAML_READ_CONTRACTS`).
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from itertools import groupby
import json
import math
from operator import attrgetter
import re
import unicodedata
from typing import Any, Callable
from urllib.parse import unquote_to_bytes

import yaml

from ..search.yaml_redaction import (  # noqa: F401  (HAMCP-642: moved; re-exported)
    _L2_BASENAME_PATTERNS,
    _L2_BASENAMES,
    _L2_SEGMENTS,
    COLLISION_MARKER,
    CONNECTION_STRING_MARKER,
    CONNECTION_URI_SUFFIX,
    CREDENTIAL_MARKER,
    CREDENTIAL_WORDS,
    DEPTH_MARKER,
    ENCODING_MARKER,
    FIELD_POSITIONS,
    Finding,
    INCLUDE_MALFORMED_MARKER,
    KNOWN_SECRET_MARKER,
    MAX_DECODE_ROUNDS,
    MAX_DEPTH,
    MAX_NODES,
    MAX_PATH_SEGMENTS,
    OUTPUT_POSITIONS,
    PATH_MASK,
    REDACTION_CATEGORIES,
    REFERENCE_MALFORMED_MARKER,
    SCANNER_REGISTRY,
    ScannerRule,
    Screened,
    _Accounting,
    _COLLISION_KEY_SETS,
    _COMPACT_WORDS,
    _CONNECTION_WORDS,
    _CONTAINS,
    _CONTROL,
    _DELIMITED_TOKEN,
    _ENV_REF,
    _ENV_REF_DEFAULT,
    _ESCAPE,
    _EncodingRefused,
    _IDENTIFIER,
    _INCLUDE,
    _INCLUDE_LIKE,
    _KEY_POSITIONS,
    _L4,
    _OPAQUE_BLOB,
    _PATH_POSITIONS,
    _PEM,
    _REFERENCE_LIKE,
    _SANITIZER_KEY_SETS,
    _SCHEME,
    _SECRET_REF,
    _SEGMENT,
    _SQLITE,
    _SQLITE_FORBIDDEN,
    _STRAY_PERCENT,
    _SUFFIXES,
    _Scan,
    _VALUE_POSITIONS,
    _WHITESPACE,
    _YAML_EXACT_KEYS,
    _canonicalize_rule,
    _compact,
    _connection_context_rule,
    _count_nodes,
    _credential_key_context_rule,
    _credential_text_delimited_rule,
    _credential_text_finding,
    _credential_text_userinfo_rule,
    _credential_text_word_rule,
    _finding,
    _key_scoped_rule,
    _key_text_rule,
    _known_secret_casefold_rule,
    _marker_lookalike_rule,
    _opaque_blob_rule,
    _opaque_blob_wrapped_rule,
    _pem_rule,
    _projectable,
    _relabeled_count,
    _rule,
    _sanitizer_rule,
    _scheme_clean,
    _userinfo,
    _word_in_compact_key,
    canonical,
    canonical_forms,
    context_key,
    credential_text,
    credential_word,
    delimited_token,
    is_connection_key,
    is_credential_key,
    key_text_unsafe,
    mint_reference,
    path_segment_safe,
    project_path,
    redaction_form,
    reference_like,
    render_markers,
    scanner_category,
    scanner_rule_ids,
    screen,
    sqlite_visible,
    truncate_breadth_first,
)
from ..sanitization import (
    ENV_VAR_REFERENCE_NAME,
    MARKER_COLLISION,
    MARKER_COLLISION_CATEGORY,
    SECRET_REFERENCE_NAME,
    EngineeringMarker,
    ReferenceMarker,
    ReferenceMarkerRegistry,
    _AUTH_FLOW_KEYS,
    _COOKIE_KEYS,
    _MATTER_CODE_KEYS,
    _MATTER_PAYLOAD_KEYS,
    _PASSWORD_KEYS,
    _TOKEN_KEYS,
    _WEBHOOK_KEYS,
    key_category,
    marker_like_text,
    normalize_key,
    sanitize_untrusted_data,
)

TOOL_NAME = "ha_config_get_yaml"
TITLE = "Read YAML Config Fragment"
# The prohibited file siblings: the legacy direct call accounts for two; the
# 9.2.0 catalog carries four, including the write and delete tools (HAMCP-319
# section 6.4; HAMCP-437 I2a retired the 8.x and 9.1 rows).
# None is ever routed; captured descriptors never grant sibling reachability.
SIBLING_TOOLS = ("ha_list_files", "ha_read_file")
_SIBLING_TOOLS_BY_VERSION: dict[str, tuple[str, ...]] = {
    # HAMCP-371: exact 9.2.0 carries the same four, all still prohibited.
    "9.2.0": ("ha_delete_file", "ha_list_files", "ha_read_file", "ha_write_file"),
}
ALL_SIBLING_TOOLS = tuple(
    sorted(set(SIBLING_TOOLS).union(*_SIBLING_TOOLS_BY_VERSION.values()))
)


def sibling_tools(version: Any) -> tuple[str, ...]:
    """The prohibited siblings accounted for one release version."""

    return _SIBLING_TOOLS_BY_VERSION.get(version, SIBLING_TOOLS)
ALLOWED_FILE = "configuration.yaml"
CORE_REQUIREMENTS = ("core.basic_rest_read", "core.basic_websocket_read")

MAX_INCLUDE_LIMITATIONS = 16
MAX_FILE_ARGUMENT_CHARS = 4_096
YAML_PATH_PATTERN = (
    r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}(\.[A-Za-z0-9_][A-Za-z0-9_-]{0,63}){0,7}$"
)
_YAML_PATH = re.compile(YAML_PATH_PATTERN)

PUBLIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["yaml_path"],
    "properties": {
        "yaml_path": {
            "type": "string",
            "pattern": YAML_PATH_PATTERN,
            "description": (
                "Dotted mapping-key path in configuration.yaml, e.g. 'recorder' "
                "or 'homeassistant.customize'. List indices are not supported. "
                "Paths naming a credential key (password, token, api_key, pin, "
                "code, ...) are refused; read the parent instead."
            ),
        },
        "file": {
            "type": "string",
            "enum": [ALLOWED_FILE],
            "default": ALLOWED_FILE,
            "description": "Only configuration.yaml is readable in this release.",
        },
    },
}

DESCRIPTION = (
    "Read one mapping-key path of configuration.yaml as parsed data "
    "(read-only).\n"
    "- Only configuration.yaml is readable; every other file, including "
    "secrets.yaml and packages/, is refused before any upstream call.\n"
    "- Values are ha-mcp's YAML 1.2 parse of the file on disk, not Home "
    "Assistant's loaded configuration, and may differ from Home Assistant's "
    "YAML 1.1 interpretation (for example on/off/yes/no and numbers with "
    "leading zeros).\n"
    "- Non-string mapping keys are converted to strings upstream; keys that "
    "convert to the same text collapse to one.\n"
    "- !secret and !env_var become {\"secret_ref\": name} and "
    "{\"env_var_ref\": name} markers; values and !env_var defaults are never "
    "returned. !include tags are returned as text and never followed.\n"
    "- Credential-shaped keys, connection strings and credential text are "
    "redacted whole (best effort; this over-redacts, for example most URLs "
    "and any text mentioning a token, auth or session). Selecting a "
    "credential-shaped path is refused.\n"
    "- Engineering makes no write or service call. The one accepted "
    "dependency: the first call may make the ha-mcp component call POST "
    "ha_mcp_tools/get_caller_token and persist the admin caller token."
)

# Response-level disclosures carried by every successful result.
K7_LIMITATION = (
    "yaml_1_2_parse:values are ha-mcp's YAML 1.2 parse and may differ from "
    "Home Assistant's YAML 1.1 interpretation"
)
K5_LIMITATION = (
    "keys_converted:non-string mapping keys are converted to strings "
    "upstream and keys with the same text collapse to one"
)
D12_LIMITATION = (
    "redaction_best_effort:a credential under an innocent key with no "
    "credential word in its text is not recognized"
)
DISCLOSURE_LIMITATIONS = (K7_LIMITATION, K5_LIMITATION, D12_LIMITATION)
K7_WARNING = (
    "Values are ha-mcp's YAML 1.2 parse of configuration.yaml and may differ "
    "from Home Assistant's YAML 1.1 interpretation."
)
ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}


# ---------------------------------------------------------------------------
# Refusals and fixed failure codes.

ARGUMENTS_INVALID = "yaml_read_arguments_invalid"
FILE_NOT_ALLOWED = "yaml_file_not_allowed"
PATH_INVALID = "yaml_path_invalid"
PATH_SENSITIVE = "yaml_path_sensitive"
FILE_NOT_ALLOWED_UPSTREAM = "yaml_file_not_allowed_upstream"
FILE_NOT_FOUND = "yaml_file_not_found"
PARSE_ERROR = "yaml_parse_error"
VALIDATION_OR_UNAVAILABLE = "yaml_upstream_validation_or_component_unavailable"
READ_FAILED = "yaml_read_failed"
IDENTITY_INVALID = "yaml_read_response_identity_invalid"

# code -> (gateway failure category, fixed public message)
FAILURES: dict[str, tuple[str, str]] = {
    ARGUMENTS_INVALID: (
        "invalid_request",
        "Arguments must be yaml_path and optionally file, both strings.",
    ),
    FILE_NOT_ALLOWED: ("invalid_request", "Only configuration.yaml is readable."),
    PATH_INVALID: (
        "invalid_request",
        "yaml_path must be a dotted mapping-key path of at most eight segments.",
    ),
    PATH_SENSITIVE: (
        "invalid_request",
        "yaml_path names a credential-shaped key; read the parent instead.",
    ),
    FILE_NOT_ALLOWED_UPSTREAM: (
        "invalid_request",
        "The upstream component refused the file path.",
    ),
    FILE_NOT_FOUND: ("resource_not_found", "configuration.yaml was not found."),
    PARSE_ERROR: (
        "upstream_error",
        "configuration.yaml could not be parsed as YAML.",
    ),
    VALIDATION_OR_UNAVAILABLE: (
        "upstream_error",
        "upstream validation failed or component unavailable",
    ),
    READ_FAILED: ("upstream_error", "upstream read failed"),
    IDENTITY_INVALID: (
        "invalid_response",
        "The upstream response did not match the reviewed shape.",
    ),
}
PRE_DISPATCH_CODES = frozenset(
    {ARGUMENTS_INVALID, FILE_NOT_ALLOWED, PATH_INVALID, PATH_SENSITIVE}
)


class YamlReadRefusal(Exception):
    """A fixed-code reader refusal. Never carries upstream text or a value."""

    def __init__(self, code: str, *, details: dict[str, Any] | None = None) -> None:
        if code not in FAILURES:
            raise ValueError("yaml_refusal_code_unknown")
        super().__init__(code)
        self.code = code
        self.category, self.message = FAILURES[code]
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# L1-L3: argument validation before admission and dispatch.

def l1_allows(file_value: Any) -> bool:
    """L1: absent, or a string byte-equal to ``configuration.yaml``."""

    return type(file_value) is str and file_value == ALLOWED_FILE


def l2_denies(file_value: str) -> bool:
    """L2 deny floor: case-insensitive on every ``/``-separated segment."""

    segments = file_value.lower().split("/")
    if any(segment in _L2_SEGMENTS or segment.startswith(".") for segment in segments):
        return True
    basename = segments[-1]
    return basename in _L2_BASENAMES or any(
        pattern.fullmatch(basename) for pattern in _L2_BASENAME_PATTERNS
    )


# The single L1-admitted value is never denied by L2.
assert not l2_denies(ALLOWED_FILE)


def validate_arguments(arguments: Any) -> str:
    """Return the accepted ``yaml_path`` or raise a pre-dispatch refusal."""

    if type(arguments) is not dict or not set(arguments) <= {"yaml_path", "file"}:
        raise YamlReadRefusal(ARGUMENTS_INVALID)
    if any(type(value) is not str for value in arguments.values()):
        raise YamlReadRefusal(ARGUMENTS_INVALID)
    if "yaml_path" not in arguments:
        raise YamlReadRefusal(ARGUMENTS_INVALID)
    if "file" in arguments:
        file_value = arguments["file"]
        if not l1_allows(file_value) or l2_denies(file_value):
            raise YamlReadRefusal(FILE_NOT_ALLOWED)
    yaml_path = arguments["yaml_path"]
    if not _YAML_PATH.fullmatch(yaml_path):
        raise YamlReadRefusal(PATH_INVALID)
    if any(is_credential_key(segment.lower()) for segment in yaml_path.split(".")):
        raise YamlReadRefusal(PATH_SENSITIVE)
    return yaml_path


def refusal_audit_details(arguments: Any) -> dict[str, int]:
    """Value-free audit detail for a refused argument: lengths only."""

    if type(arguments) is not dict:
        return {}
    return {
        f"{name}_length": len(value)
        for name, value in sorted(arguments.items())
        if name in {"yaml_path", "file"} and type(value) is str
    }


# ---------------------------------------------------------------------------
# Version-keyed read contracts (HAMCP-319 section 6.4).

# The match keys each contract accepts at the ingress boundary. 8.x sends
# include_content=false and accepts exactly these three; 9.1.0 additionally
# accepts ``content``, which is scanned and deleted before anything else.
_MATCH_KEYS = frozenset({"file", "yaml_path", "parsed"})
_MATCH_KEYS_9_1 = frozenset({"file", "yaml_path", "parsed", "content"})


@dataclass(frozen=True)
class YamlReadContract:
    """The closed argument and response contract of one release line."""

    contract_id: str
    include_content: bool
    tag_scan: bool
    match_keys: frozenset[str]


_CONTRACT_8 = YamlReadContract("hamcp162-yaml-read-8x-v1", False, False, _MATCH_KEYS)
_CONTRACT_9_1 = YamlReadContract(
    "hamcp319-yaml-read-9-1-v1", True, True, _MATCH_KEYS_9_1
)
# One explicit contract per admitted version. A version without a row is
# never admitted (``withheld_reason``) and a route entry for it never
# dispatches (``contract_for``).
YAML_READ_CONTRACTS: dict[str, YamlReadContract] = {
    # HAMCP-371 SY (docs/evidence/hamcp371/sy-yaml-read-path.md):
    # tools_yaml_read.py is byte-identical at 51e3aac7 and the tools_filesystem
    # functions it imports are unchanged by AST hash.
    "9.2.0": _CONTRACT_9_1,
}


def contract_for(entry: Any = None) -> YamlReadContract:
    """The read contract of a route entry's version-bound adapter token.

    ``None`` is the legacy direct call (8.x shape). A token or version with
    no compiled contract fails closed before any upstream call.
    """

    if entry is None:
        return _CONTRACT_8
    restrictions = getattr(entry, "argument_restrictions", ())
    binding = ADAPTER_TOKENS.get(restrictions[0]) if len(restrictions) == 1 else None
    contract = YAML_READ_CONTRACTS.get(binding.version) if binding is not None else None
    if contract is None:
        raise YamlReadRefusal(READ_FAILED)
    return contract


def upstream_arguments(yaml_path: str, *, entry: Any = None) -> dict[str, Any]:
    """The only argument shape Engineering ever sends upstream.

    ``include_content`` is true only under a contract with a tag scan
    (9.1.0); the text is then requested for the scan only.
    """

    contract = contract_for(entry)
    return {
        "yaml_path": yaml_path,
        "file": ALLOWED_FILE,
        "include_content": contract.include_content,
        "include_parsed": True,
    }




# ---------------------------------------------------------------------------
# Response decoding, identity validation and error classification (K3).


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_member")
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise ValueError("non_finite_number")


def _parse_finite_float(value: str) -> float:
    # HAMCP-471: an exponent overflow such as 1e999 never reaches
    # parse_constant; the float parser returns infinity.
    parsed = float(value)
    if not math.isfinite(parsed):
        _reject_constant(value)
    return parsed


def _strict_json(text: str) -> Any:
    return json.loads(
        text,
        object_pairs_hook=_reject_duplicates,
        parse_constant=_reject_constant,
        parse_float=_parse_finite_float,
    )


def _canonical_text(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _single_text(call_result: Any) -> str:
    content = call_result.get("content") if type(call_result) is dict else None
    if (
        type(content) is not list
        or len(content) != 1
        or type(content[0]) is not dict
        or content[0].get("type") != "text"
        or type(content[0].get("text")) is not str
    ):
        raise YamlReadRefusal(IDENTITY_INVALID)
    return content[0]["text"]


_SUCCESS_KEYS = frozenset(
    {"success", "yaml_path", "matches", "count", "files_searched",
     "files_unreadable", "warnings"}
)


def decode_success(call_result: Any, yaml_path: str) -> tuple[bool, Any]:
    """Validate the exact success identity; return (found, parsed)."""

    text = _single_text(call_result)
    try:
        payload = _strict_json(text)
        structured = call_result.get("structuredContent")
        if structured is not None and _canonical_text(structured) != _canonical_text(payload):
            raise YamlReadRefusal(IDENTITY_INVALID)
    except (RecursionError, TypeError, UnicodeError, ValueError):
        raise YamlReadRefusal(IDENTITY_INVALID) from None
    if type(payload) is not dict or not set(payload) <= _SUCCESS_KEYS:
        raise YamlReadRefusal(IDENTITY_INVALID)
    if not {"success", "yaml_path", "matches", "count", "files_searched",
            "files_unreadable"} <= set(payload):
        raise YamlReadRefusal(IDENTITY_INVALID)
    matches = payload["matches"]
    count = payload["count"]
    if (
        payload["success"] is not True
        or payload["yaml_path"] != yaml_path
        or type(payload["yaml_path"]) is not str
        or type(payload["files_searched"]) is not int
        or payload["files_searched"] != 1
        or type(payload["files_unreadable"]) is not int
        or payload["files_unreadable"] != 0
        or type(matches) is not list
        or type(count) is not int
        or count != len(matches)
        or count not in (0, 1)
    ):
        raise YamlReadRefusal(IDENTITY_INVALID)
    if "warnings" in payload and payload["warnings"] != []:
        raise YamlReadRefusal(IDENTITY_INVALID)
    if not matches:
        return False, None
    match = matches[0]
    if (
        type(match) is not dict
        or set(match) != _MATCH_KEYS
        or match["file"] != ALLOWED_FILE
        or match["yaml_path"] != yaml_path
    ):
        raise YamlReadRefusal(IDENTITY_INVALID)
    return True, match["parsed"]


_PARSE_POSITION = re.compile(r"at line (\d{1,7}), column (\d{1,7})")


def classify_error(call_result: Any) -> YamlReadRefusal:
    """K2/K3/K4: map an upstream error to a fixed code; no upstream text."""

    try:
        payload = _strict_json(_single_text(call_result))
    except (YamlReadRefusal, RecursionError, TypeError, UnicodeError, ValueError):
        return YamlReadRefusal(READ_FAILED)
    if type(payload) is not dict or payload.get("success") is not False:
        return YamlReadRefusal(READ_FAILED)
    error = payload.get("error")
    if type(error) is str:
        # Component string error.
        if error.startswith("Path not allowed"):
            return YamlReadRefusal(FILE_NOT_ALLOWED_UPSTREAM)
        if error.startswith("File does not exist"):
            return YamlReadRefusal(FILE_NOT_FOUND)
        return YamlReadRefusal(READ_FAILED)
    if type(error) is dict:
        # ha-mcp structured error object.
        code = error.get("code")
        if code == "CONFIG_INVALID":
            message = error.get("message")
            position = (
                _PARSE_POSITION.search(message) if type(message) is str else None
            )
            details = (
                {"line": int(position[1]), "column": int(position[2])}
                if position
                else {}
            )
            return YamlReadRefusal(PARSE_ERROR, details=details)
        if code == "VALIDATION_FAILED":
            return YamlReadRefusal(VALIDATION_OR_UNAVAILABLE)
    return YamlReadRefusal(READ_FAILED)


# ---------------------------------------------------------------------------
# HAMCP-319 section 6.4: the bounded, constructor-free tag scan (9.1.0).

# Rule 1: the scan cap is the projection bound (the route's response limit).
MAX_SCAN_BYTES = 60_000
# Rule 3: the 2.2.1 preserved set. A tag is preserved only when its exact
# source text is one of these (no handle redefinition, no escapes).
PRESERVED_TAGS = frozenset(
    {
        "!include", "!include_dir_list", "!include_dir_merge_list",
        "!include_dir_named", "!include_dir_merge_named", "!secret", "!env_var",
    }
)
# Rule 4: the closed allowlist of lossy tag names; every other tag (and any
# directive that can redefine a handle) is the generic ``unknown_tag``.
INPUT_TAG = "!input"
UNKNOWN_TAG = "unknown_tag"
LOSSY_TAG_NAMES = frozenset({INPUT_TAG, UNKNOWN_TAG})
TAG_LOSSLESS = "lossless"
TAG_LOSSY = "lossy"
TAG_UNAVAILABLE = "unavailable"
TAG_NOT_APPLICABLE = "not_applicable"
TAG_COMPLETENESS_VALUES = frozenset(
    {TAG_LOSSLESS, TAG_LOSSY, TAG_UNAVAILABLE, TAG_NOT_APPLICABLE}
)
TAG_LOSSY_LIMITATION = (
    "yaml_tag_lossy:a YAML tag outside the preserved set was dropped from the "
    "parsed value"
)
TAG_UNAVAILABLE_LIMITATION = (
    "yaml_tag_scan_unavailable:tag preservation could not be verified"
)


@dataclass(frozen=True)
class TagScan:
    """The value-free outcome of one tag scan. Never carries tag text."""

    completeness: str
    lossy_tags: tuple[str, ...] = ()

    @property
    def lossy(self) -> bool | None:
        if self.completeness == TAG_LOSSY:
            return True
        if self.completeness == TAG_LOSSLESS:
            return False
        return None


_SCAN_UNAVAILABLE = TagScan(TAG_UNAVAILABLE)
_SCAN_NOT_APPLICABLE = TagScan(TAG_NOT_APPLICABLE)


def scan_tags(content: Any) -> TagScan:
    """Rules 1-5: classify the tags of one raw subtree text.

    Only the YAML tokenizer and event parser run (``yaml.scan`` and
    ``yaml.parse``): nothing is constructed, loaded, resolved or followed,
    and quoted scalars and comments yield no tag token. Non-text, oversize,
    unencodable, untokenizable or structurally incomplete (for example
    truncated) input is ``unavailable``, never lossless. The returned names
    come only from :data:`LOSSY_TAG_NAMES`.
    """

    if type(content) is not str:
        return _SCAN_UNAVAILABLE
    try:
        if len(content.encode("utf-8", "strict")) > MAX_SCAN_BYTES:
            return _SCAN_UNAVAILABLE
    except UnicodeError:
        return _SCAN_UNAVAILABLE
    lossy: set[str] = set()
    try:
        # Events only: an unclosed flow collection or a broken indentation
        # tokenizes but cannot be a whole subtree, so it is unavailable.
        for _event in yaml.parse(content, Loader=yaml.BaseLoader):
            pass
        for token in yaml.scan(content, Loader=yaml.BaseLoader):
            if isinstance(token, yaml.DirectiveToken):
                lossy.add(UNKNOWN_TAG)
            elif isinstance(token, yaml.TagToken):
                raw = content[token.start_mark.index : token.end_mark.index]
                if raw in PRESERVED_TAGS:
                    continue
                lossy.add(INPUT_TAG if raw == INPUT_TAG else UNKNOWN_TAG)
    except Exception:
        return _SCAN_UNAVAILABLE
    if lossy:
        return TagScan(TAG_LOSSY, tuple(sorted(lossy)))
    return TagScan(TAG_LOSSLESS)


def _scrub(call_result: Any) -> None:
    # Rule 6 on failure: no raw text survives in the caller's object.
    if type(call_result) is dict:
        call_result["content"] = []
        call_result.pop("structuredContent", None)


def strip_content(
    call_result: Any, yaml_path: str, contract: YamlReadContract
) -> TagScan:
    """Rules 5-6: scan the text channel's subtree text, then delete it.

    ``content`` is accepted only as a match key of the contract. The text
    channel is strictly decoded (duplicate members refused); when the
    structured channel is present its ``content`` must be byte-identical.
    ``content`` is then deleted from every match in both channels, and
    ``call_result`` is rewritten in place to the stripped channels, so the
    agreement checks and every later step see no raw text. Any failure
    scrubs ``call_result`` and refuses with a fixed code.
    """

    try:
        text = _single_text(call_result)
        try:
            payload = _strict_json(text)
        except (RecursionError, TypeError, UnicodeError, ValueError):
            raise YamlReadRefusal(IDENTITY_INVALID) from None
        structured = call_result.get("structuredContent")
        if structured is not None and type(structured) is not dict:
            raise YamlReadRefusal(IDENTITY_INVALID)
        if type(payload) is not dict:
            raise YamlReadRefusal(IDENTITY_INVALID)
        channels = [payload] + ([structured] if structured is not None else [])
        match_lists = [channel.get("matches") for channel in channels]
        if any(type(matches) is not list for matches in match_lists):
            raise YamlReadRefusal(IDENTITY_INVALID)
        if len({len(matches) for matches in match_lists}) != 1:
            raise YamlReadRefusal(IDENTITY_INVALID)
        for row in zip(*match_lists):
            if any(type(match) is not dict for match in row):
                raise YamlReadRefusal(IDENTITY_INVALID)
            if any(not set(match) <= contract.match_keys for match in row):
                raise YamlReadRefusal(IDENTITY_INVALID)
            first = row[0]
            for other in row[1:]:
                if ("content" in first) != ("content" in other) or (
                    "content" in first
                    and (
                        type(first["content"]) is not type(other["content"])
                        or first["content"] != other["content"]
                    )
                ):
                    raise YamlReadRefusal(IDENTITY_INVALID)
        text_matches = match_lists[0]
        if not text_matches:
            scan = _SCAN_NOT_APPLICABLE
        elif len(text_matches) == 1 and "content" in text_matches[0]:
            scan = scan_tags(text_matches[0]["content"])
        else:
            scan = _SCAN_UNAVAILABLE
        for matches in match_lists:
            for match in matches:
                match.pop("content", None)
        stripped_text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except YamlReadRefusal:
        _scrub(call_result)
        raise
    except Exception:
        _scrub(call_result)
        raise YamlReadRefusal(IDENTITY_INVALID) from None
    call_result["content"] = [{"type": "text", "text": stripped_text}]
    if structured is not None:
        call_result["structuredContent"] = structured
    return scan


# ---------------------------------------------------------------------------
# The whole success projection: L4, caps, L5, rendering and the envelope.


# H1: the source-defined text of the envelope. ``seal`` keeps these strings
# only where its input is byte-equal to one of them.
ENVELOPE_VOCABULARY = frozenset(
    {
        "file",
        "yaml_path",
        "source",
        "found",
        "value",
        "completeness",
        "limitations",
        "redaction",
        "redacted_field_count",
        "categories",
        "line",
        "column",
        "failure_category",
        ALLOWED_FILE,
        "disk",
        "complete",
        "partial",
        "include_not_followed_truncated",
        "tag_completeness",
        "tag_lossy",
        "lossy_tags",
        *TAG_COMPLETENESS_VALUES,
        *LOSSY_TAG_NAMES,
        TAG_LOSSY_LIMITATION,
        TAG_UNAVAILABLE_LIMITATION,
        K7_WARNING,
        *DISCLOSURE_LIMITATIONS,
        *(code for code in FAILURES),
        *(category for category, _message in FAILURES.values()),
        *(message for _category, message in FAILURES.values()),
    }
)


# H4: the constants ``seal`` keeps without the rules: the envelope text, the
# field names and the redaction categories a summary can name.
SEAL_VOCABULARY = ENVELOPE_VOCABULARY | REDACTION_CATEGORIES | frozenset(FIELD_POSITIONS)
SOURCE = "disk"


@dataclass(frozen=True)
class YamlReadResult:
    envelope: dict[str, Any]
    redacted_field_count: int
    redaction_categories: tuple[str, ...]
    partial: bool
    sanitization_failed: bool = False


def seal(
    value: dict[str, Any],
    known_secrets: tuple[str, ...],
    vocabulary: frozenset[str] = frozenset(),
) -> tuple[Any, int, set[str]]:
    """H1/H4: the final pass over a body of client-visible fields.

    ``value`` is a mapping of top-level fields named in
    :data:`FIELD_POSITIONS`; an unknown field fails the read. Every key and
    string in it passes :func:`screen` in its field's position, with its key
    path as context; only an exact source-defined constant of ``vocabulary``
    (``SEAL_VOCABULARY`` plus the gateway's own constants) is kept without
    the rules. Its text is the same for every configuration and upstream,
    so it cannot carry upstream, caller or configured text. The shared
    sanitizer also runs on the whole body and the walk is parallel to its
    output: a shape change fails the read, and a string it changed that the
    screen kept takes its value (defense in depth). A number or flag under
    a credential or connection key becomes a marker. Returns the sealed
    value and the count and categories of the changes.
    """

    if type(value) is not dict:
        raise YamlReadRefusal(READ_FAILED)
    vocabulary = SEAL_VOCABULARY | vocabulary
    # H3: no input text counts as already redacted; marker-shaped text is
    # replaced whole.
    result = sanitize_untrusted_data(
        value, known_secrets=known_secrets, identity_markers_only=True
    )
    if result.failed_closed:
        raise YamlReadRefusal(READ_FAILED)
    walk = _Seal(
        known_secrets,
        vocabulary,
        min(result.redaction_categories, default="sanitization_failure"),
    )
    sealed = walk.node(value, result.value, None, ())
    return sealed, walk.account.redacted, set(walk.account.categories)


class _Seal:
    def __init__(
        self, known_secrets: tuple[str, ...], vocabulary: frozenset[str], l5_category: str
    ) -> None:
        self.known_secrets = known_secrets
        self.vocabulary = vocabulary
        self.l5_category = l5_category
        self.account = _Accounting()

    def node(
        self, original: Any, cleaned: Any, position: str | None, path: tuple[str, ...]
    ) -> Any:
        if type(original) is str:
            if type(cleaned) is not str or position is None:
                raise YamlReadRefusal(READ_FAILED)
            screened = screen(
                original,
                self.known_secrets,
                position=position,
                path=path,
                vocabulary=self.vocabulary,
            )
            if not screened.kept:
                # Byte-identical replacement text is not a visible change.
                if screened.text != original:
                    self.account.record(screened.category)
                return screened.text
            if original not in self.vocabulary and cleaned != original:
                self.account.record(self.l5_category)
                return cleaned
            return original
        if type(original) is dict:
            if type(cleaned) is not dict or len(cleaned) != len(original):
                raise YamlReadRefusal(READ_FAILED)
            sealed: dict[str, Any] = {}
            for (key, child), (cleaned_key, cleaned_child) in zip(
                original.items(), cleaned.items()
            ):
                if type(key) is not str or type(cleaned_key) is not str:
                    raise YamlReadRefusal(READ_FAILED)
                child_position = position
                if position is None:
                    child_position = FIELD_POSITIONS.get(key)
                    if child_position is None:
                        raise YamlReadRefusal(READ_FAILED)
                shown = self.key(key, cleaned_key, path)
                if shown in sealed:
                    raise YamlReadRefusal(READ_FAILED)
                sealed[shown] = self.node(
                    child, cleaned_child, child_position, path + (context_key(key),)
                )
            return sealed
        if type(original) is list:
            if type(cleaned) is not list or len(cleaned) != len(original) or position is None:
                raise YamlReadRefusal(READ_FAILED)
            return [
                self.node(child, cleaned_child, position, path)
                for child, cleaned_child in zip(original, cleaned)
            ]
        if (original is None or type(original) in (bool, int, float)) and position is not None:
            if any(is_credential_key(key) or is_connection_key(key) for key in path):
                self.account.record("credential_key")
                return CREDENTIAL_MARKER
            if type(cleaned) is not type(original) or cleaned != original:
                self.account.record(self.l5_category)
                return cleaned
            return original
        raise YamlReadRefusal(READ_FAILED)

    def key(self, key: str, cleaned_key: str, path: tuple[str, ...]) -> str:
        screened = screen(
            key, self.known_secrets, position="key", path=path, vocabulary=self.vocabulary
        )
        if screened.kept:
            if key not in self.vocabulary and cleaned_key != key:
                self.account.record(self.l5_category)
                return cleaned_key
            return key
        if screened.text != key:
            self.account.record(screened.category)
        if screened.projectable and cleaned_key != key:
            # H1: L5 replaced each known-secret occurrence in the key.
            return cleaned_key
        return screened.text


def seal_response(
    body: dict[str, Any],
    known_secrets: tuple[str, ...],
    vocabulary: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """H1: seal every gateway response field except the reader's own value.

    ``data`` on success is the ``project_success`` envelope, already sealed
    field by field; it is reinserted unchanged so its rendered markers stay
    intact (R8). Every other field (summary, warnings, metadata, error,
    message, details, timing, request id) passes ``seal``. Key order is kept.
    """

    # The ``data`` key itself still passes; only its value is held back.
    rest = {key: None if key == "data" else child for key, child in body.items()}
    sealed, _count, _categories = seal(rest, known_secrets, vocabulary | {"data"})
    if list(sealed) != list(rest):
        raise YamlReadRefusal(READ_FAILED)
    return {key: body["data"] if key == "data" else sealed[key] for key in body}


def project_success(
    call_result: Any,
    yaml_path: str,
    *,
    known_secrets: tuple[str, ...] = (),
    max_string: int | None = None,
    entry: Any = None,
) -> YamlReadResult:
    contract = contract_for(entry)
    tag_scan: TagScan | None = None
    if contract.tag_scan:
        # Section 6.4 rule 6: the raw text is scanned and deleted from both
        # channels before the agreement checks below.
        tag_scan = strip_content(call_result, yaml_path, contract)
    found, parsed = decode_success(call_result, yaml_path)
    registry = ReferenceMarkerRegistry()
    limitations: list[str] = []
    redacted = 0
    categories: set[str] = set()
    value: Any = None
    partial = False
    sanitization_failed = False
    if found:
        # H2: truncation runs first, on the decoded upstream tree. Redaction
        # then judges exactly the shapes that can be returned, and work is
        # bounded by the node cap.
        kept, omitted = truncate_breadth_first(parsed)
        if omitted:
            partial = True
            limitations.append(f"value_truncated:{omitted} nodes omitted")
        prefix = yaml_path.split(".")
        walker = _L4(known_secrets, registry)
        redacted_tree = walker.redact(kept, list(prefix), [segment.lower() for segment in prefix], 1)
        account = walker.account
        if account.depth_truncated:
            partial = True
            limitations.append(f"value_depth_limited:{MAX_DEPTH}")
        includes = sorted(set(account.includes))
        if includes:
            partial = True
            limitations.extend(
                f"include_not_followed:{path}"
                for path in includes[:MAX_INCLUDE_LIMITATIONS]
            )
            if len(includes) > MAX_INCLUDE_LIMITATIONS:
                limitations.append("include_not_followed_truncated")
        sanitation = sanitize_untrusted_data(
            redacted_tree,
            known_secrets=known_secrets,
            max_string=max_string,
            preserve_reference_markers=registry,
            identity_markers_only=True,
        )
        sanitization_failed = sanitation.failed_closed
        if sanitation.truncated_field_count:
            partial = True
            limitations.append(
                f"strings_truncated:{sanitation.truncated_field_count}"
            )
        value = render_markers(sanitation.value, registry, account)
        redacted += account.redacted + sanitation.redacted_field_count - _relabeled_count(
            redacted_tree, sanitation.value, registry
        )
        categories |= account.categories | set(sanitation.redaction_categories)
    if tag_scan is not None and not found:
        tag_scan = _SCAN_NOT_APPLICABLE
    if tag_scan is not None and tag_scan.completeness == TAG_LOSSY:
        partial = True
        limitations.append(TAG_LOSSY_LIMITATION)
    elif tag_scan is not None and tag_scan.completeness == TAG_UNAVAILABLE:
        partial = True
        limitations.append(TAG_UNAVAILABLE_LIMITATION)
    limitations.extend(DISCLOSURE_LIMITATIONS)
    # H1/H4: every envelope field passes the final pass. The value (already
    # screened by L4 and through L5 above) is held back as None so its
    # rendered markers stay intact; the requested path gets the key-path
    # projection.
    body: dict[str, Any] = {
        "file": ALLOWED_FILE,
        "yaml_path": project_path(yaml_path.split("."), known_secrets),
        "source": SOURCE,
        "found": found,
        "value": None,
        "completeness": "partial" if partial else "complete",
    }
    if tag_scan is not None:
        body["tag_completeness"] = tag_scan.completeness
        body["tag_lossy"] = tag_scan.lossy
        body["lossy_tags"] = list(tag_scan.lossy_tags)
    body["limitations"] = limitations
    fields, sealed, sealed_categories = seal(body, known_secrets)
    redacted += sealed
    categories |= sealed_categories
    if redacted:
        # HAMCP-191 Finding 11: a redacted read is partial, never complete.
        partial = True
        fields["completeness"] = "partial"
    summary, _count, _categories = seal(
        {"redaction": {"redacted_field_count": redacted, "categories": sorted(categories)}},
        known_secrets,
    )
    envelope = {
        "file": fields["file"],
        "yaml_path": fields["yaml_path"],
        "source": fields["source"],
        "found": fields["found"],
        "value": value,
        "completeness": fields["completeness"],
    }
    if tag_scan is not None:
        for name in ("tag_completeness", "tag_lossy", "lossy_tags"):
            envelope[name] = fields[name]
    envelope["limitations"] = fields["limitations"]
    envelope["redaction"] = summary["redaction"]
    return YamlReadResult(
        envelope=envelope,
        redacted_field_count=redacted,
        redaction_categories=tuple(sorted(categories)),
        partial=partial,
        sanitization_failed=sanitization_failed,
    )


# ---------------------------------------------------------------------------
# Optional reviewed-tool admission (design §5.2, owner decisions D2 and D7).
#
# Bindings are compiled from the D1 capture (docs/evidence/hamcp162). They are
# never derived from a live observation: an observed descriptor can only
# match a binding, never create or widen one.

BINDING_MODEL = "hamcp162-optional-tool-binding-v1"
RUNTIME_MODEL = "ha-mcp-operational-tool-descriptor-v2"
ARGUMENT_CONSTRAINTS_ID = "hamcp162-yaml-fragment-read-arguments-v1"
INPUT_SCHEMA_FINGERPRINT = (
    "29c61932fef093a1c826aa150b9824724326fe38fb1d5e7fcbed5083d54f9b9a"
)
TOP_LEVEL_FIELDS = (
    "_meta", "annotations", "description", "inputSchema", "name",
    "outputSchema", "title",
)
_GET_YAML_RUNTIME = (
    "75d623c93573aee91b9d78723f71ac1de30c688efda78bb48033dd62a196d007"
)
# HAMCP-319: the 9.1.0 descriptor, computed by the repository's own
# ``runtime_contract_fingerprint`` and ``schema_fingerprint`` from
# docs/evidence/hamcp319/phase1/catalogs/full-1.json (/tools/12).
ARGUMENT_CONSTRAINTS_ID_9_1 = "hamcp319-yaml-fragment-read-arguments-9-1-v1"
INPUT_SCHEMA_FINGERPRINT_9_1 = (
    "870b75b78aca0c16c9bde227c4c8d21f27f4e71963f73c9538ed911c836e37d6"
)
_GET_YAML_RUNTIME_BY_VERSION = {
    # HAMCP-371: computed from the 9.2.0 filesystem-on capture below; the
    # descriptor is byte-identical to 9.1.2.
    "9.2.0": "e5100d0819eab49dfe9cf56335bd3544694de420c2cfe29a8578c77d58e0f3d1",
}
_SAME = "f31334156d7e5209dfc90f4f42f19e829fa93f75741665019395b045576b09a5"
_TITLE_FP = "b5a58f2039cce78043c7e31875567abf2a0b4114ea7880071aaa09ab791cbce8"
# Per-component hashes for reason codes and diagnostics only. They never
# decide admission (R4).
_GET_YAML_DIAGNOSTICS = {
    "/_meta": "f535d29daa8306a1a10d58af032e7b650ca8ac8760558638c5515ed4af64bb55",
    "/_meta/fastmcp/tags": "dfe77884725873810db0f7b4def09c1f98b92f9d7fea790137b93b5745b00e1e",
    "/_meta/ha_mcp/llm_api_exposed": _SAME,
    "/_meta/ha_mcp/pinned": _SAME,
    "/_meta/ha_mcp/policy/deployment": "2e2c0ec055a41040c4442e9937319e1dce57868490940812a7cdeecaaebe9e9c",
    "/_meta/ha_mcp/policy/enabled": _SAME,
    "/_meta/ha_mcp/policy/live": _SAME,
    "/_meta/ha_mcp/policy/rules": "811b653edaf0d2809f19593484e4555c471f955271369b69cdeb3262696470e6",
    "/annotations": "3b57d136bd405ccf36a181b0c7aeecd323a5544ecff2e199c88e6d1aff54b950",
    "/annotations/title": _TITLE_FP,
    "/description": "2e4d072d031700da738a26ea8578aabfca6b8477ec607505238c950eb8893674",
    "/execution": "f35a0cf0ef896a2236d8419cac8a2d85bfb33d12859af555f9cf7825dc785109",
    "/inputSchema": INPUT_SCHEMA_FINGERPRINT,
    "/outputSchema": "7751ca245b89acd7d145f5c7b68cb80458b8d38bfe36a965a332f56bc2525a8c",
    "/title": _TITLE_FP,
}
_ABSENT = "f35a0cf0ef896a2236d8419cac8a2d85bfb33d12859af555f9cf7825dc785109"
_GET_YAML_DIAGNOSTICS_9_1 = {
    "/_meta": "36149887dee98728eee05c63b226325c78238bd93bfccb439a597e892fafedeb",
    "/_meta/fastmcp/tags": "dfe77884725873810db0f7b4def09c1f98b92f9d7fea790137b93b5745b00e1e",
    "/_meta/ha_mcp/llm_api_exposed": _ABSENT,
    "/_meta/ha_mcp/pinned": _ABSENT,
    "/_meta/ha_mcp/policy/deployment": _ABSENT,
    "/_meta/ha_mcp/policy/enabled": _ABSENT,
    "/_meta/ha_mcp/policy/live": _ABSENT,
    "/_meta/ha_mcp/policy/rules": _ABSENT,
    "/annotations": "cc2c3bd53d929b386904a9b83750221266332231505479b14416c2ab98efa512",
    "/annotations/title": _TITLE_FP,
    "/description": "cd5d89a5ff7cd0d53bd1af3fe088063a0e876af7bf23a92609aea2e9b640f510",
    "/execution": _ABSENT,
    "/inputSchema": INPUT_SCHEMA_FINGERPRINT_9_1,
    "/outputSchema": "7751ca245b89acd7d145f5c7b68cb80458b8d38bfe36a965a332f56bc2525a8c",
    "/title": _TITLE_FP,
}
_GET_YAML_DIAGNOSTICS_BY_VERSION = {
    "9.2.0": _GET_YAML_DIAGNOSTICS_9_1,
}
DIAGNOSTIC_POINTERS = tuple(sorted(_GET_YAML_DIAGNOSTICS))
assert all(
    tuple(sorted(table)) == DIAGNOSTIC_POINTERS
    for table in _GET_YAML_DIAGNOSTICS_BY_VERSION.values()
)
# The four dynamic policy pointers are projected by the v2 model; a
# difference there is never named as the drift reason.
_POLICY_POINTERS = frozenset(
    pointer for pointer in DIAGNOSTIC_POINTERS
    if pointer.startswith("/_meta/ha_mcp/policy/")
)
_DIAGNOSTIC_REASONS = (
    ("/inputSchema", "optional_input_schema_changed"),
    ("/outputSchema", "optional_output_schema_changed"),
    ("/description", "optional_description_changed"),
    ("/annotations", "optional_annotations_changed"),
    ("/title", "optional_title_changed"),
    ("/execution", "optional_execution_changed"),
    ("/_meta", "optional_meta_changed"),
)


@dataclass(frozen=True)
class OptionalToolBinding:
    version: str
    tool_name: str
    classification: str
    adapter_token: str | None
    runtime_contract_fingerprint: str
    runtime_contract_fingerprint_model: str
    top_level_fields: tuple[str, ...]
    source_commit: str
    capture_resource: str
    capture_sha256: str
    binding_model: str = BINDING_MODEL
    input_schema_fingerprint: str = INPUT_SCHEMA_FINGERPRINT
    argument_constraints_id: str = ARGUMENT_CONSTRAINTS_ID


_CAPTURES = {
    # HAMCP-371 S8 profiles-2: exact standalone 9.2.0 filesystem-on capture
    # (SHA256SUMS entries out/standalone-9.2.0-fs-on/capture-1.json and -2).
    "9.2.0": (
        "51e3aac788482a081807591cd5d58d07dc4e540b",
        "docs/evidence/hamcp371/s8/profiles-2/out/standalone-9.2.0-fs-on/capture.json",
        "8a4d3770f04159b2362308a4207230866dbcf1a1f3e3bb2c5076aeaae000efab",
    ),
}
_SIBLING_RUNTIME = {
    # HAMCP-371: three 9.2.0 siblings are byte-identical to 9.1.2; the write
    # tool's descriptor changed. All four stay prohibited and never route.
    ("9.2.0", "ha_delete_file"): "be5ce90da53a6261268888fe5905fb3658141a066c4ae827f93b1e4e667ae7e2",
    ("9.2.0", "ha_list_files"): "3067d3b409433dffe271d029290a982bc83822e8c93a2d50ec928fd8015a9368",
    ("9.2.0", "ha_read_file"): "23be6da4beb909264997d88911624318a3ef80077943b26e20c3e6c6a2b66534",
    ("9.2.0", "ha_write_file"): "bff12e49d5942240622b584f73c77401bb9eafe66c5f0136cdbb871af98a1a2f",
}
_INPUT_SCHEMA_BY_VERSION = {
    "9.2.0": INPUT_SCHEMA_FINGERPRINT_9_1,
}
_ARGUMENT_CONSTRAINTS_BY_VERSION = {
    "9.2.0": ARGUMENT_CONSTRAINTS_ID_9_1,
}


def _binding(version: str, tool: str, runtime: str, token: str | None) -> OptionalToolBinding:
    commit, resource, digest = _CAPTURES[version]
    return OptionalToolBinding(
        version=version,
        tool_name=tool,
        classification=(
            "mixed_or_requires_wrapper" if tool == TOOL_NAME else "prohibited"
        ),
        adapter_token=token,
        runtime_contract_fingerprint=runtime,
        runtime_contract_fingerprint_model=RUNTIME_MODEL,
        top_level_fields=TOP_LEVEL_FIELDS,
        source_commit=commit,
        capture_resource=resource,
        capture_sha256=digest,
        input_schema_fingerprint=_INPUT_SCHEMA_BY_VERSION.get(
            version, INPUT_SCHEMA_FINGERPRINT
        ),
        argument_constraints_id=_ARGUMENT_CONSTRAINTS_BY_VERSION.get(
            version, ARGUMENT_CONSTRAINTS_ID
        ),
    )


OPTIONAL_TOOL_BINDINGS: dict[tuple[str, str], OptionalToolBinding] = {
    **{
        (version, TOOL_NAME): _binding(
            version, TOOL_NAME, _GET_YAML_RUNTIME_BY_VERSION[version],
            f"ha-mcp-{version}-yaml-fragment-read-v1",
        )
        for version in _CAPTURES
    },
    **{
        (version, tool): _binding(version, tool, runtime, None)
        for (version, tool), runtime in _SIBLING_RUNTIME.items()
    },
}
ADAPTER_TOKENS = {
    binding.adapter_token: binding
    for binding in OPTIONAL_TOOL_BINDINGS.values()
    if binding.adapter_token is not None
}
# One explicit disposition for every registry version (HAMCP-184 rule): no
# default exists, and a disposition is never inferred from provider
# dispositions. HAMCP-437 I2a: 9.2.0 is the only registry version; every
# older release is refused through the unknown-version path.
OPTIONAL_TOOL_DISPOSITIONS: dict[str, str] = {
    # HAMCP-371 N29: admitted under the unchanged 9.1 read contract; the
    # replay conditions are tests/test_hamcp371_real_core_replay.py.
    "9.2.0": "admitted",
}
OPTIONAL_NAMES = (TOOL_NAME,) + SIBLING_TOOLS
ALL_OPTIONAL_NAMES = (TOOL_NAME,) + ALL_SIBLING_TOOLS


def optional_names(version: Any) -> tuple[str, ...]:
    """The reader and the prohibited siblings accounted for one version."""

    return (TOOL_NAME,) + sibling_tools(version)


class OptionalBindingError(ValueError):
    """The compiled optional-tool tables disagree with the release registry."""


def validate_bindings_against_registry(registry: Any) -> None:
    """Load assertions: exact version coverage and matching models."""

    versions = {release.version for release in registry.releases}
    if set(OPTIONAL_TOOL_DISPOSITIONS) != versions:
        raise OptionalBindingError("optional_disposition_versions_mismatch")
    if any(
        value not in {"admitted", "held"}
        for value in OPTIONAL_TOOL_DISPOSITIONS.values()
    ):
        raise OptionalBindingError("optional_disposition_invalid")
    by_version = {release.version: release for release in registry.releases}
    for (version, tool), binding in OPTIONAL_TOOL_BINDINGS.items():
        release = by_version.get(version)
        if release is None or binding.version != version or binding.tool_name != tool:
            raise OptionalBindingError("optional_binding_version_unknown")
        if binding.runtime_contract_fingerprint_model != (
            release.runtime_contract_fingerprint_model
        ):
            raise OptionalBindingError("optional_binding_model_mismatch")
        if binding.binding_model != BINDING_MODEL:
            raise OptionalBindingError("optional_binding_model_invalid")
    for version, disposition in OPTIONAL_TOOL_DISPOSITIONS.items():
        if disposition == "admitted" and (version, TOOL_NAME) not in OPTIONAL_TOOL_BINDINGS:
            raise OptionalBindingError("optional_admitted_binding_absent")
        if disposition == "admitted" and version not in YAML_READ_CONTRACTS:
            raise OptionalBindingError("optional_admitted_contract_absent")


def binding_contract_fingerprint(binding: OptionalToolBinding, disposition: str) -> str:
    from ..ha_mcp_readmission.models import evidence_fingerprint

    return evidence_fingerprint(
        _contract_material(
            binding,
            runtime=binding.runtime_contract_fingerprint,
            top_level_fields=binding.top_level_fields,
            disposition=disposition,
        )
    )


def descriptor_diagnostic_fingerprints(tool: Any) -> dict[str, str]:
    from ..upstream_tool_policy import schema_fingerprint

    values: dict[str, str] = {}
    for pointer in DIAGNOSTIC_POINTERS:
        current: Any = tool
        present = True
        for name in pointer.lstrip("/").split("/"):
            if not isinstance(current, dict) or name not in current:
                present = False
                current = None
                break
            current = current[name]
        try:
            values[pointer] = schema_fingerprint(
                {"present": present, "value": current if present else None}
            )
        except (TypeError, ValueError, UnicodeError, OverflowError):
            values[pointer] = "invalid"
    return values


def _observed_runtime(tool: dict[str, Any], model: str) -> str | None:
    from ..upstream_tool_policy import runtime_contract_fingerprint

    try:
        return runtime_contract_fingerprint(tool, model=model)
    except Exception:
        return None


@dataclass(frozen=True)
class OptionalMatch:
    status: str  # "matched" | "absent" | "drift"
    reason: str | None
    observed_runtime_contract_fingerprint: str | None


def match_descriptor(tools: Any, binding: OptionalToolBinding) -> OptionalMatch:
    """R4: exactly one occurrence, equal top-level keys, equal v2 fingerprint."""

    occurrences = [
        item for item in tuple(tools)
        if isinstance(item, dict) and item.get("name") == binding.tool_name
    ]
    if not occurrences:
        return OptionalMatch("absent", None, None)
    if len(occurrences) > 1:
        return OptionalMatch("drift", "optional_descriptor_duplicate", None)
    tool = occurrences[0]
    observed = _observed_runtime(tool, binding.runtime_contract_fingerprint_model)
    if tuple(sorted(str(key) for key in tool)) != binding.top_level_fields:
        return OptionalMatch("drift", "optional_descriptor_fields_changed", observed)
    if observed == binding.runtime_contract_fingerprint:
        return OptionalMatch("matched", None, observed)
    reason = "optional_descriptor_contract_changed"
    expected = _GET_YAML_DIAGNOSTICS_BY_VERSION.get(binding.version)
    if binding.tool_name == TOOL_NAME and expected is not None:
        diagnostics = descriptor_diagnostic_fingerprints(tool)
        changed = {
            pointer for pointer in DIAGNOSTIC_POINTERS
            if pointer not in _POLICY_POINTERS
            and diagnostics.get(pointer) != expected[pointer]
        }
        for prefix, code in _DIAGNOSTIC_REASONS:
            if any(pointer == prefix or pointer.startswith(prefix + "/") for pointer in changed):
                reason = code
                break
    return OptionalMatch("drift", reason, observed)


@dataclass(frozen=True)
class OptionalAdmission:
    """The evaluated optional-tool state for one catalog and release.

    ``status`` is one of the ``server_info`` values: ``admitted``,
    ``optional_absent``, ``quarantined:<reason>``, ``held``,
    ``withheld:<reason>`` or ``prohibited_withheld`` (siblings).
    """

    version: str | None
    tools: tuple[tuple[str, str], ...]
    binding: OptionalToolBinding | None
    contract_fingerprint: str | None
    observed_tool: dict[str, Any] | None
    accounted_names: tuple[str, ...]

    @property
    def status(self) -> str:
        return dict(self.tools)[TOOL_NAME]

    @property
    def admitted(self) -> bool:
        return self.status == "admitted" and self.binding is not None


def withheld_reason(release: Any, *, signed_selection: bool) -> str | None:
    """Admission rules 1-4; ``None`` means the extension may be attached."""

    if release is None:
        return "optional_binding_absent"
    if signed_selection:
        return "optional_signed_selection"
    if release.provider_disposition("read_gateway") != "admitted":
        return "optional_disposition_held"
    disposition = OPTIONAL_TOOL_DISPOSITIONS.get(release.version)
    if disposition != "admitted":
        return "optional_disposition_held"
    binding = OPTIONAL_TOOL_BINDINGS.get((release.version, TOOL_NAME))
    if binding is None:
        return "optional_binding_absent"
    if binding.source_commit != release.source_commit:
        return "optional_source_commit_mismatch"
    if release.version not in YAML_READ_CONTRACTS:
        return "optional_contract_absent"
    return None


def evaluate_optional(
    tools: Any,
    release: Any,
    *,
    signed_selection: bool = False,
) -> OptionalAdmission:
    """Evaluate the optional reader and its prohibited siblings.

    The result never touches stock accounting. Only an exact R4 match under
    an admitted disposition and binding yields ``admitted``.
    """

    version = getattr(release, "version", None)
    observed_names = {
        item.get("name") for item in tuple(tools) if isinstance(item, dict)
    }
    states: dict[str, str] = {}
    accounted: list[str] = []
    for sibling in sibling_tools(version):
        states[sibling] = (
            "prohibited_withheld" if sibling in observed_names else "optional_absent"
        )
        if (version, sibling) in OPTIONAL_TOOL_BINDINGS and sibling in observed_names:
            accounted.append(sibling)
    binding = OPTIONAL_TOOL_BINDINGS.get((version, TOOL_NAME))
    if binding is not None and TOOL_NAME in observed_names:
        accounted.append(TOOL_NAME)
    observed_tool = None
    contract = None
    if TOOL_NAME not in observed_names:
        states[TOOL_NAME] = "optional_absent"
    else:
        reason = withheld_reason(release, signed_selection=signed_selection)
        if reason == "optional_disposition_held":
            states[TOOL_NAME] = "held"
        elif reason is not None:
            states[TOOL_NAME] = f"withheld:{reason}"
        else:
            match = match_descriptor(tools, binding)
            if match.status == "matched":
                states[TOOL_NAME] = "admitted"
                observed_tool = next(
                    item for item in tuple(tools)
                    if isinstance(item, dict) and item.get("name") == TOOL_NAME
                )
                contract = binding_contract_fingerprint(binding, "admitted")
            else:
                states[TOOL_NAME] = f"quarantined:{match.reason}"
    return OptionalAdmission(
        version=version,
        tools=tuple(sorted(states.items())),
        binding=binding if states[TOOL_NAME] == "admitted" else None,
        contract_fingerprint=contract,
        observed_tool=observed_tool,
        accounted_names=tuple(sorted(accounted)),
    )


def sibling_drift(tools: Any, version: str | None) -> tuple[tuple[str, str], ...]:
    """Report drift in a prohibited sibling. It never changes admission."""

    drift = []
    for sibling in sibling_tools(version):
        binding = OPTIONAL_TOOL_BINDINGS.get((version, sibling))
        if binding is None:
            continue
        match = match_descriptor(tools, binding)
        if match.status == "drift":
            drift.append((sibling, match.reason))
    return tuple(drift)


def is_yaml_adapter(entry: Any) -> bool:
    restrictions = getattr(entry, "argument_restrictions", ())
    binding = ADAPTER_TOKENS.get(restrictions[0]) if len(restrictions) == 1 else None
    return (
        binding is not None
        and entry.upstream_name == TOOL_NAME
        and entry.exposed_name == TOOL_NAME
        and entry.classification == "mixed_or_requires_wrapper"
        and entry.input_schema_fingerprint == binding.input_schema_fingerprint
        and entry.reviewed_annotations.read_only
        and not entry.reviewed_annotations.destructive
    )


def synthesized_policy_entry(binding: OptionalToolBinding) -> Any:
    """The binary-owned route entry for an admitted binding.

    It is built at runtime and never added to a policy document, so stock
    policy digests, counts and order fingerprints are unchanged.
    """

    from ..upstream_tool_policy import ReviewedToolAnnotations, UpstreamToolPolicyEntry

    if binding.tool_name != TOOL_NAME or binding.adapter_token is None:
        raise OptionalBindingError("optional_binding_not_routable")
    return UpstreamToolPolicyEntry(
        upstream_name=TOOL_NAME,
        exposed_name=TOOL_NAME,
        description=DESCRIPTION,
        classification="mixed_or_requires_wrapper",
        input_schema_fingerprint=binding.input_schema_fingerprint,
        reason=(
            "HAMCP-162 optional reviewed tool: configuration.yaml fragment "
            "read through a closed Engineering-built argument shape."
        ),
        collision_status="none",
        collision_policy="alias_upstream_on_collision",
        argument_restrictions=(binding.adapter_token,),
        response_limit_bytes=MAX_SCAN_BYTES,
        timeout_seconds=60.0,
        source_evidence=(binding.capture_resource, binding.capture_sha256),
        reviewed_annotations=ReviewedToolAnnotations(
            read_only=True,
            destructive=False,
            idempotent=True,
            open_world=False,
        ),
    )


def _contract_material(
    binding: OptionalToolBinding,
    *,
    runtime: str | None,
    top_level_fields: tuple[str, ...],
    disposition: str,
) -> dict[str, Any]:
    return {
        "model": binding.binding_model,
        "tool_name": binding.tool_name,
        "classification": binding.classification,
        "adapter_token": binding.adapter_token,
        "argument_constraints_id": binding.argument_constraints_id,
        "runtime_contract_fingerprint": runtime,
        "runtime_contract_fingerprint_model": (
            binding.runtime_contract_fingerprint_model
        ),
        "top_level_fields": list(top_level_fields),
        "version": binding.version,
        "source_commit": binding.source_commit,
        "disposition": disposition,
    }


def observed_contract_fingerprint(
    tool: Any,
    binding: OptionalToolBinding,
) -> str:
    """The optional contract fingerprint computed from one observed descriptor.

    It equals ``binding_contract_fingerprint(binding, "admitted")`` exactly
    when the descriptor's top-level fields and v2 runtime fingerprint match.
    """

    from ..ha_mcp_readmission.models import evidence_fingerprint

    if not isinstance(tool, dict):
        return evidence_fingerprint({"invalid_optional_descriptor": True})
    return evidence_fingerprint(
        _contract_material(
            binding,
            runtime=_observed_runtime(
                tool, binding.runtime_contract_fingerprint_model
            ),
            top_level_fields=tuple(sorted(str(key) for key in tool)),
            disposition="admitted",
        )
    )


def extension_profile(release: Any, binding: OptionalToolBinding) -> Any:
    """The optional extension profile for a ``compiled_exact`` selection."""

    from ..ha_mcp_readmission.models import (
        CapabilityContract,
        CapabilityKind,
        CapabilityProfile,
        UpstreamSurface,
    )

    contract = binding_contract_fingerprint(binding, "admitted")
    return CapabilityProfile(
        profile_id=(
            f"ha-mcp-optional-yaml-{binding.version}-"
            f"{contract.removeprefix('sha256:')[:16]}"
        ),
        profile_version=1,
        surface=UpstreamSurface.HA_MCP,
        adapter_id=binding.adapter_token,
        expected_identity=release.server_name,
        supported_protocols=release.allowed_protocol_versions,
        capabilities=(
            CapabilityContract(
                capability_id=TOOL_NAME,
                kind=CapabilityKind.ORDINARY_READ,
                contract_fingerprint=contract,
                optional=True,
            ),
        ),
    )
