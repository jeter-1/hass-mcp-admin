"""One shared redaction layer for every YAML reader (HAMCP-642).

The screen, scanner rules, canonicalization, breadth-first truncation,
reference markers and key-path projection that the YAML reader applies to a
parsed value before it leaves the process. They were written for the
``ha_config_get_yaml`` adapter (HAMCP-162) and live here unchanged so the
native reader (``search/config_files.py``) and every consumer share one
implementation without depending on the adapter module, which is retired.
``providers/upstream_yaml_reader.py`` re-exports every name below.

This module imports only :mod:`..sanitization`; it must not import anything
from ``providers/`` (the adapter imports it).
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

from .. import secret_set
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

MAX_DEPTH = 24
MAX_NODES = 4_000
MAX_DECODE_ROUNDS = 4
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")

# L2 deny floor: segment names, basenames and basename patterns.
_L2_SEGMENTS = frozenset(
    {
        ".storage", ".cloud", ".git", "ssl", "www", "custom_components",
        "blueprints", "backups", "deps", "tts", "packages", ".ha_mcp_tools",
    }
)
_L2_BASENAMES = frozenset({"secrets.yaml", "secrets.yml", "approval_pin.json"})
_L2_BASENAME_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r".*secret.*", r".*credential.*", r".*token.*", r".*\.pem", r".*\.key",
        r".*\.crt", r".*\.csr", r".*\.der", r".*\.p12", r".*\.pfx", r".*\.jks",
        r".*\.db", r".*\.db-.*", r".*\.sqlite.*", r".*\.json", r".*\.log.*",
        r"id_rsa.*", r"id_ed25519.*",
    )
)

# ---------------------------------------------------------------------------
# Rule A: canonicalization.

_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")
_STRAY_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class _EncodingRefused(ValueError):
    pass


def canonical(raw: str) -> tuple[str, int]:
    """Rule A then NFKC and casefold. Returns (canonical text, rounds)."""

    text, rounds, _decoded = canonical_forms(raw)
    return text, rounds


def canonical_forms(raw: str) -> tuple[str, int, str]:
    """Return (canonical text, rounds, decoded NFKC text before casefold)."""

    value = raw
    rounds = MAX_DECODE_ROUNDS
    for count in range(MAX_DECODE_ROUNDS):
        if not _ESCAPE.search(value):
            rounds = count
            break
        if _STRAY_PERCENT.search(value):
            raise _EncodingRefused("ambiguous")
        try:
            decoded = unquote_to_bytes(value).decode("utf-8", "strict")
        except (UnicodeError, ValueError):
            raise _EncodingRefused("invalid") from None
        if Counter(_CONTROL.findall(decoded)) - Counter(_CONTROL.findall(value)):
            raise _EncodingRefused("control")
        value = decoded
    try:
        decoded = unicodedata.normalize("NFKC", value)
        text = decoded.casefold()
    except (TypeError, ValueError):
        raise _EncodingRefused("invalid") from None
    # One final check: covers a value still escaped after the last round and
    # an escape introduced by NFKC (fullwidth percent).
    if _ESCAPE.search(text):
        raise _EncodingRefused("non_converging")
    return text, rounds, decoded


# ---------------------------------------------------------------------------
# is_credential_key, rule B, rule C' and K1.

CREDENTIAL_WORDS = (
    "pwd", "passw", "secret", "token", "apikey", "api_key", "api-key", "auth",
    "credential", "private", "bearer", "cookie", "session",
)
_COMPACT_WORDS = tuple(sorted({re.sub("[^a-z0-9]", "", word) for word in CREDENTIAL_WORDS}))
_DELIMITED_TOKEN = re.compile(r"\b(pass|key)\s*[=:]")
_CONNECTION_WORDS = ("url", "uri", "dsn", "connect", "connstr", "database")
_IDENTIFIER = re.compile(r"[a-z0-9_.-]+")
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]{0,31})://")
_SQLITE = re.compile(r"sqlite:///[a-z0-9_./-]+")
_SQLITE_FORBIDDEN = re.compile("[\x00-\x1f\x7f  ]")
_SANITIZER_KEY_SETS = frozenset().union(
    _TOKEN_KEYS, _PASSWORD_KEYS, _COOKIE_KEYS, _WEBHOOK_KEYS, _AUTH_FLOW_KEYS,
    _MATTER_CODE_KEYS, _MATTER_PAYLOAD_KEYS,
)
_YAML_EXACT_KEYS = frozenset(
    "api_password apikey app_key app_secret auth auth_token bearer_token "
    "consumer_key consumer_secret access_key secret_key private_key "
    "encryption_key psk pin code passcode key pwd pass".split()
)
_CONTAINS = (
    "password", "passwd", "passphrase", "secret", "token", "credential",
    "api_key", "apikey", "private_key",
)
_SUFFIXES = ("_pin", "_code", "_psk", "_key", "_pass", "_pwd")


def _compact(text: str) -> str:
    return re.sub("[^a-z0-9]", "", text)


def _word_in_compact_key(canonical_key: str) -> bool:
    compact = _compact(canonical_key)
    return any(word in compact for word in _COMPACT_WORDS)


def is_credential_key(canonical_key: str) -> bool:
    """The one shared predicate of L3 and L4 (input is a canonical key)."""

    normalized = re.sub("[^a-z0-9]+", "_", canonical_key).strip("_")
    return (
        normalized in _SANITIZER_KEY_SETS
        or normalized in _YAML_EXACT_KEYS
        or any(part in normalized for part in _CONTAINS)
        or normalized.endswith(_SUFFIXES)
        or _word_in_compact_key(canonical_key)
    )


def is_connection_key(canonical_key: str) -> bool:
    compact = _compact(canonical_key)
    return any(word in compact for word in _CONNECTION_WORDS)


def _userinfo(text: str) -> bool:
    index = text.find("://")
    return index >= 0 and "@" in text[index + 3 :]


def credential_word(canonical_text: str) -> bool:
    """C'2: a credential word anywhere in the text (substring)."""

    return any(word in canonical_text for word in CREDENTIAL_WORDS)


def delimited_token(canonical_text: str) -> bool:
    """C'3: a delimited credential token."""

    return _DELIMITED_TOKEN.search(canonical_text) is not None


def credential_text(canonical_text: str) -> bool:
    """C'1 userinfo, C'2 credential word (substring), C'3 delimited token."""

    return (
        _userinfo(canonical_text)
        or credential_word(canonical_text)
        or delimited_token(canonical_text)
    )


def key_text_unsafe(canonical_key: str) -> bool:
    """K1: a key whose own text would carry a credential."""

    if _userinfo(canonical_key):
        return True
    return (
        _word_in_compact_key(canonical_key)
        or _DELIMITED_TOKEN.search(canonical_key) is not None
    ) and not _IDENTIFIER.fullmatch(canonical_key)


def sqlite_visible(raw: str, canonical_text: str, rounds: int) -> bool:
    """R11: the one exact safe shape visible under a connection key."""

    if not _SQLITE.fullmatch(canonical_text) or _SQLITE_FORBIDDEN.search(canonical_text):
        return False
    if ".." in canonical_text.split("/"):
        return False
    return rounds == 0 and canonical_text == raw


CREDENTIAL_MARKER = "[REDACTED:credential_key]"
ENCODING_MARKER = "[REDACTED:encoding]"
CONNECTION_STRING_MARKER = "[REDACTED:connection_string]"
CONNECTION_URI_SUFFIX = "://[REDACTED:connection_uri]"
REFERENCE_MALFORMED_MARKER = "[REDACTED:reference_malformed]"
COLLISION_MARKER = "[REDACTED:reference_marker_collision]"
INCLUDE_MALFORMED_MARKER = "[REDACTED:include_malformed]"
DEPTH_MARKER = "[TRUNCATED:max_depth]"


def redaction_form(
    canonical_text: str | None, known_secrets: tuple[str, ...] = ()
) -> tuple[str, str]:
    """C' redaction form: at most the canonical scheme survives.

    The scheme is upstream text, so it is kept only when it passes the
    uniform screen, which includes the C' credential words (H3 sweep, H4).
    """

    match = _SCHEME.match(canonical_text) if isinstance(canonical_text, str) else None
    if match and _scheme_clean(match[1], known_secrets):
        return match[1] + CONNECTION_URI_SUFFIX, "connection_uri"
    return CONNECTION_STRING_MARKER, "connection_string"


def _scheme_clean(scheme: str, known_secrets: tuple[str, ...]) -> bool:
    # H4: the kept scheme is emitted text, so it passes the uniform screen.
    return screen(scheme, known_secrets, position="value").kept


# ---------------------------------------------------------------------------
# Reference markers, includes and the other value scanners.

_SECRET_REF = re.compile(r"!secret (" + SECRET_REFERENCE_NAME.pattern + r")")
_ENV_REF = re.compile(r"!env_var (" + ENV_VAR_REFERENCE_NAME.pattern + r")")
_ENV_REF_DEFAULT = re.compile(
    r"!env_var (" + ENV_VAR_REFERENCE_NAME.pattern + r") .+", re.DOTALL
)
_REFERENCE_LIKE = re.compile(r"\s*(?:!secret|!env_var)", re.IGNORECASE)
_INCLUDE = re.compile(
    r"!include(?:_dir_list|_dir_named|_dir_merge_list|_dir_merge_named)? "
    r"([A-Za-z0-9_./-]{1,256})"
)
_INCLUDE_LIKE = re.compile(r"\s*!include", re.IGNORECASE)
_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE|ENCRYPTED PRIVATE KEY|"
    r"OPENSSH PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----",
    re.IGNORECASE,
)
_OPAQUE_BLOB = re.compile(r"[A-Za-z0-9+/=]{200,}")
_WHITESPACE = re.compile(r"\s+")
_COLLISION_KEY_SETS = (
    frozenset({"secret_ref"}),
    frozenset({"env_var_ref"}),
    frozenset({"env_var_ref", "default_redacted"}),
)


def scanner_category(text: str, known_secrets: tuple[str, ...]) -> str | None:
    """The per-form rules of :data:`SCANNER_REGISTRY` on one form of text.

    These are the existing sanitizer patterns plus PEM and opaque-blob
    detection, in registration order.
    """

    # HAMCP-726: every screen also sees the process-wide known-secret set.
    known_secrets = secret_set.union(tuple(known_secrets))
    for rule in SCANNER_REGISTRY:
        if rule.per_form:
            category = rule.check(text, known_secrets)
            if category is not None:
                return category
    return None


# ---------------------------------------------------------------------------
# H4: the uniform pipeline.

# Every position a reader response can carry a string in. ``screen`` refuses
# any other position, so a new output field cannot bypass it silently.
OUTPUT_POSITIONS = frozenset(
    {
        # The value tree (L4).
        "value", "list_item", "key", "reference_name",
        # Key paths shown as text.
        "yaml_path", "include_path",
        # The reader envelope.
        "envelope", "limitation", "redaction",
        # The gateway response fields.
        "operation", "summary", "warning", "metadata", "timing", "request_id",
        "error", "error_code", "message", "details", "retryable", "status",
    }
)
_PATH_POSITIONS = frozenset({"yaml_path", "include_path"})
_KEY_POSITIONS = frozenset({"key", "reference_name"})
_VALUE_POSITIONS = frozenset({"value", "list_item"})

# A sealed body's top-level field -> the position of every string under it.
# Keys at every level are screened in position ``key``.
FIELD_POSITIONS: dict[str, str] = {
    "file": "envelope",
    "source": "envelope",
    "found": "envelope",
    "value": "envelope",
    "completeness": "envelope",
    "data": "envelope",
    "yaml_path": "yaml_path",
    "limitations": "limitation",
    "redaction": "redaction",
    "operation": "operation",
    "summary": "summary",
    "warnings": "warning",
    "metadata": "metadata",
    "timing": "timing",
    "request_id": "request_id",
    "error": "error",
    "error_code": "error_code",
    "message": "message",
    "details": "details",
    "retryable": "retryable",
    "success": "status",
    # HAMCP-319 section 6.4: the 9.1.0 tag-scan disclosure.
    "tag_completeness": "envelope",
    "tag_lossy": "envelope",
    "lossy_tags": "envelope",
    # HAMCP-642: the native reader's disclosure of what it read and what it
    # did not (names of files under the mount, merged package slugs, and the
    # closed not-read causes).
    "includes_followed": "envelope",
    "files_read": "envelope",
    "packages_merged": "envelope",
    "not_read": "envelope",
}
assert set(FIELD_POSITIONS.values()) <= OUTPUT_POSITIONS


@dataclass(frozen=True)
class ScannerRule:
    """One rule of the uniform screen (M1).

    A text rule's ``check(scan)`` returns ``(replacement, category)`` or
    None. A per-form rule's ``check(form, known_secrets)`` runs on the raw,
    decoded and canonical forms and returns a category or None; its
    replacement is ``[REDACTED:<category>]``.
    """

    rule_id: str
    check: Callable[..., Any]
    per_form: bool = False


@dataclass(frozen=True)
class Finding:
    """The rule that decided a string, and its replacement."""

    rule: str
    replacement: str
    category: str


@dataclass
class _Scan:
    """One string under screening; ``canonicalize`` fills the forms."""

    text: str
    known_secrets: tuple[str, ...]
    position: str
    path: tuple[str, ...]
    context: tuple[str, ...]
    canonical_text: str = ""
    rounds: int = 0
    decoded: str = ""

    def forms(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self.text, self.decoded, self.canonical_text)))


# M1: the rules ``screen`` applies, in registration order, to every string
# in every position. A rule exists only by registering here, and
# :func:`_finding` runs exactly this registry, so no rule can run without
# being enumerable (and so covered by the H4 matrix). "sanitizer" is the
# shared sanitizer's whole rule set (its segment and serialized rules and
# the configured known secrets). The one position difference is owner
# decision D12: a value or list item is not judged by key_text (a
# credential spelled without a credential word stays visible there); every
# other position gets key_text too.
SCANNER_REGISTRY: tuple[ScannerRule, ...] = ()


def _rule(rule_id: str, *, per_form: bool = False) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def register(check: Callable[..., Any]) -> Callable[..., Any]:
        global SCANNER_REGISTRY
        if any(rule.rule_id == rule_id for rule in SCANNER_REGISTRY):
            raise ValueError("yaml_screen_rule_duplicate")
        SCANNER_REGISTRY = (*SCANNER_REGISTRY, ScannerRule(rule_id, check, per_form))
        return check

    return register


def scanner_rule_ids() -> tuple[str, ...]:
    """The registered rule ids, in execution order."""

    return tuple(rule.rule_id for rule in SCANNER_REGISTRY)


@_rule("credential_key_context")
def _credential_key_context_rule(scan: _Scan) -> tuple[str, str] | None:
    if any(is_credential_key(key) for key in scan.context):
        return CREDENTIAL_MARKER, "credential_key"
    return None


@_rule("key_scoped")
def _key_scoped_rule(scan: _Scan) -> tuple[str, str] | None:
    # Rule B, shared with the sanitizer.
    normalized = tuple(normalize_key(key) for key in scan.context)
    for index, key in enumerate(normalized):
        category = key_category(key, normalized[:index])
        if category is not None:
            return f"[REDACTED:{category}]", category
    return None


@_rule("canonicalize")
def _canonicalize_rule(scan: _Scan) -> tuple[str, str] | None:
    # Rule A; every later rule reads the forms it fills in.
    try:
        scan.canonical_text, scan.rounds, scan.decoded = canonical_forms(scan.text)
    except _EncodingRefused:
        return ENCODING_MARKER, "encoding"
    return None


@_rule("marker_lookalike")
def _marker_lookalike_rule(scan: _Scan) -> tuple[str, str] | None:
    if marker_like_text(scan.text):
        return MARKER_COLLISION, MARKER_COLLISION_CATEGORY
    return None


# credential_text_* and key_text. A key name is shown and its value is
# withheld by credential_key_context, so an identifier-shaped key name is
# not itself judged by credential words (K1). A value or list item gets C'
# only: owner decision D12 accepts a credential spelled without a
# credential word (``p_w_d=``, ``pass_word=``) as visible there. Every other
# string gets all four rules.
def _credential_text_finding(
    scan: _Scan, predicate: Callable[[str], bool]
) -> tuple[str, str] | None:
    if scan.position in _KEY_POSITIONS or not predicate(scan.canonical_text):
        return None
    if scan.position in _PATH_POSITIONS:
        return CREDENTIAL_MARKER, "credential_key"
    return redaction_form(scan.canonical_text, scan.known_secrets)


@_rule("credential_text_userinfo")
def _credential_text_userinfo_rule(scan: _Scan) -> tuple[str, str] | None:
    return _credential_text_finding(scan, _userinfo)


@_rule("credential_text_word")
def _credential_text_word_rule(scan: _Scan) -> tuple[str, str] | None:
    return _credential_text_finding(scan, credential_word)


@_rule("credential_text_delimited")
def _credential_text_delimited_rule(scan: _Scan) -> tuple[str, str] | None:
    return _credential_text_finding(scan, delimited_token)


@_rule("key_text")
def _key_text_rule(scan: _Scan) -> tuple[str, str] | None:
    canonical_text = scan.canonical_text
    if scan.position in _PATH_POSITIONS:
        if is_credential_key(canonical_text) or key_text_unsafe(canonical_text):
            return CREDENTIAL_MARKER, "credential_key"
    elif scan.position in _KEY_POSITIONS:
        if key_text_unsafe(canonical_text):
            return CONNECTION_STRING_MARKER, "connection_string"
    elif scan.position not in _VALUE_POSITIONS and key_text_unsafe(canonical_text):
        return redaction_form(canonical_text, scan.known_secrets)
    return None


@_rule("connection_context")
def _connection_context_rule(scan: _Scan) -> tuple[str, str] | None:
    # R11 exempts the exact SQLite value shape from this rule only, so the
    # scanners below still run on that shape.
    if any(is_connection_key(key) for key in scan.context) and not (
        scan.position in _VALUE_POSITIONS
        and sqlite_visible(scan.text, scan.canonical_text, scan.rounds)
    ):
        if scan.position in _KEY_POSITIONS:
            return CONNECTION_STRING_MARKER, "connection_string"
        return redaction_form(scan.canonical_text, scan.known_secrets)
    return None


@_rule("sanitizer", per_form=True)
def _sanitizer_rule(form: str, known_secrets: tuple[str, ...]) -> str | None:
    # identity_markers_only (H3): marker-shaped text is never skipped as
    # already redacted, and is itself a finding.
    result = sanitize_untrusted_data(
        form, known_secrets=known_secrets, identity_markers_only=True
    )
    if result.failed_closed:
        return "sanitization_failure"
    if result.redaction_applied:
        return sorted(result.redaction_categories)[0]
    return None


@_rule("pem", per_form=True)
def _pem_rule(form: str, known_secrets: tuple[str, ...]) -> str | None:
    return "pem" if _PEM.search(form) else None


@_rule("opaque_blob", per_form=True)
def _opaque_blob_rule(form: str, known_secrets: tuple[str, ...]) -> str | None:
    return "opaque_blob" if _OPAQUE_BLOB.search(form) else None


@_rule("opaque_blob_wrapped", per_form=True)
def _opaque_blob_wrapped_rule(form: str, known_secrets: tuple[str, ...]) -> str | None:
    # A1: a key body wrapped by newlines or spaces has no single 200-run, so
    # the run is also sought with all whitespace removed. This covers a text
    # made only of base64 characters and whitespace as well.
    return "opaque_blob" if _OPAQUE_BLOB.search(_WHITESPACE.sub("", form)) else None


@_rule("known_secret_casefold")
def _known_secret_casefold_rule(scan: _Scan) -> tuple[str, str] | None:
    if any(
        secret.casefold() in scan.canonical_text
        for secret in scan.known_secrets
        if secret
    ):
        return KNOWN_SECRET_MARKER, "token"
    return None

# Every category a redaction summary can name.
REDACTION_CATEGORIES = frozenset(
    {
        # The reader's own.
        "credential_key", "encoding", "connection_string", "connection_uri",
        "reference_malformed", "reference_marker_collision", "include_malformed",
        "env_var_default", "pem", "opaque_blob", "sanitization_failure",
        MARKER_COLLISION_CATEGORY,
        # The shared sanitizer's.
        "token", "password", "auth_cookie", "url_credentials",
        "webhook_identifier", "webhook_secret", "auth_flow",
        "matter_setup_payload", "matter_setup_code", "thread_credential",
        "reference_marker",
    }
)
KNOWN_SECRET_MARKER = "[REDACTED:token]"


@dataclass(frozen=True)
class Screened:
    """One ``screen`` decision.

    ``text`` is the input when ``kept``, otherwise its replacement.
    ``projectable`` (keys only): the only finding is a configured known
    secret, so the key may be shown with each occurrence replaced (H1).
    """

    kept: bool
    text: str
    category: str | None = None
    projectable: bool = False


def screen(
    text: str,
    known_secrets: tuple[str, ...],
    *,
    position: str,
    path: tuple[str, ...] = (),
    vocabulary: frozenset[str] = frozenset(),
) -> Screened:
    """H4: the single entry point for every string the reader can emit.

    ``position`` is one of :data:`OUTPUT_POSITIONS`. ``path`` holds the
    canonical keys above the string (for a reference name, the key whose
    value it was). Only a byte-exact match of a source-defined constant in
    ``vocabulary`` is kept without the rules; every other string gets every
    rule of :data:`SCANNER_REGISTRY` (in a value or list item, all but
    key_text: D12) on its raw, decoded and canonical forms. There is no fast path for
    already-canonical text. A finding replaces
    the string whole (a key path segment becomes ``*``).
    """

    if position not in OUTPUT_POSITIONS:
        raise ValueError("yaml_screen_position_unknown")
    if type(text) is not str:
        raise TypeError("yaml_screen_text_not_str")
    # HAMCP-726: every screen also sees the process-wide known-secret set.
    known_secrets = secret_set.union(tuple(known_secrets))
    if text in vocabulary:
        return Screened(True, text)
    finding = _finding(text, known_secrets, position, tuple(path))
    if finding is None:
        return Screened(True, text)
    replacement, category = finding.replacement, finding.category
    if position in _PATH_POSITIONS:
        replacement = PATH_MASK
    return Screened(
        False,
        replacement,
        category,
        position == "key" and _projectable(text, known_secrets, tuple(path)),
    )


def _finding(
    text: str, known_secrets: tuple[str, ...], position: str, path: tuple[str, ...]
) -> Finding | None:
    """The first rule of :data:`SCANNER_REGISTRY` that ``text`` triggers.

    This is the only executor: it runs the registry in order and holds no
    check of its own. Consecutive per-form rules run form-major (every such
    rule on the raw form, then on the decoded form, then on the canonical
    form).
    """

    # A reference name may sit under a credential key; the key above it is
    # the context.
    context = path[:-1] if position == "reference_name" else path
    scan = _Scan(text, known_secrets, position, path, context)
    for per_form, group in groupby(SCANNER_REGISTRY, attrgetter("per_form")):
        rules = tuple(group)
        if per_form:
            for form in scan.forms():
                for rule in rules:
                    category = rule.check(form, known_secrets)
                    if category is not None:
                        return Finding(rule.rule_id, f"[REDACTED:{category}]", category)
        else:
            for rule in rules:
                found = rule.check(scan)
                if found is not None:
                    return Finding(rule.rule_id, *found)
    return None


def context_key(key: str) -> str:
    """A key's canonical form as path context (casefold when refused)."""

    try:
        return canonical(key)[0]
    except _EncodingRefused:
        return key.casefold()


def _projectable(text: str, known_secrets: tuple[str, ...], path: tuple[str, ...]) -> bool:
    """H1: a key whose only finding is a configured known secret.

    The key text with every occurrence removed must pass the whole screen;
    L5 then shows the key with each occurrence replaced by its marker.
    """

    present = sorted(
        {secret for secret in known_secrets if secret and secret in text},
        key=len,
        reverse=True,
    )
    if not present:
        return False
    residue = text
    for secret in present:
        residue = residue.replace(secret, " ")
    return _finding(residue, known_secrets, "key", path) is None


def mint_reference(
    value: str,
    known_secrets: tuple[str, ...],
    registry: ReferenceMarkerRegistry,
    path: tuple[str, ...] = (),
) -> ReferenceMarker | None:
    """Mint a marker from a whole scalar string into ``registry``, or return None.

    This is the only place a marker is created. L5 and rendering trust a
    marker only by its identity in the registry of the same read (H2).
    """

    for pattern, default_redacted in ((_SECRET_REF, False), (_ENV_REF, False)):
        match = pattern.fullmatch(value)
        if match:
            kind = "secret" if pattern is _SECRET_REF else "env_var"
            name = match[1]
            break
    else:
        match = _ENV_REF_DEFAULT.fullmatch(value)
        if not match:
            return None
        kind, name, default_redacted = "env_var", match[1], True
    if not screen(name, known_secrets, position="reference_name", path=path).kept:
        return None
    return registry.mint(kind=kind, name=name, default_redacted=default_redacted)


def reference_like(value: str) -> bool:
    return _REFERENCE_LIKE.match(value) is not None


# ---------------------------------------------------------------------------
# H1: client-visible key paths (include limitations and the requested path).

MAX_PATH_SEGMENTS = 16
PATH_MASK = "*"


def path_segment_safe(
    segment: str,
    known_secrets: tuple[str, ...],
    position: str = "yaml_path",
    context: tuple[str, ...] = (),
) -> bool:
    """A key-path segment may be shown only if it is bounded and ``screen``
    keeps it under ``context``, the segments above it (in a path position
    the segment's own text is also checked as a credential key, K1 key text
    and C' credential text)."""

    if type(segment) is not str or not _SEGMENT.fullmatch(segment):
        return False
    return screen(segment, known_secrets, position=position, path=context).kept


def project_path(
    segments: list[str], known_secrets: tuple[str, ...], position: str = "yaml_path"
) -> str:
    """Safe display projection of a key path for client-visible text.

    The first unsafe segment, or a segment past the bound, becomes ``*`` and
    ends the path, so a path never carries key text that the value tree
    would redact. Each segment is screened with the segments above it as
    its context, as a key in the value tree is (H4).
    """

    shown: list[str] = []
    for segment in segments:
        if len(shown) >= MAX_PATH_SEGMENTS or not path_segment_safe(
            segment, known_secrets, position, tuple(shown)
        ):
            shown.append(PATH_MASK)
            break
        shown.append(segment)
    return ".".join(shown)


# ---------------------------------------------------------------------------
# L4: path-context redaction over absolute canonical key paths.


@dataclass
class _Accounting:
    redacted: int = 0
    categories: set[str] | None = None
    includes: list[str] | None = None
    depth_truncated: int = 0

    def __post_init__(self) -> None:
        self.categories = set()
        self.includes = []

    def record(self, category: str) -> None:
        self.redacted += 1
        self.categories.add(category)


class _L4:
    def __init__(
        self, known_secrets: tuple[str, ...], registry: ReferenceMarkerRegistry
    ) -> None:
        self.known_secrets = known_secrets
        self.registry = registry
        self.account = _Accounting()

    def redact(
        self,
        value: Any,
        display: list[str],
        cpath: list[str],
        depth: int,
        position: str = "value",
    ) -> Any:
        first_credential = next(
            (index for index, key in enumerate(cpath) if is_credential_key(key)), None
        )
        if first_credential is not None:
            if first_credential == len(cpath) - 1 and type(value) is str:
                marker = mint_reference(
                    value, self.known_secrets, self.registry, tuple(cpath)
                )
                if marker is not None:
                    return self._minted(marker)
            self.account.record("credential_key")
            return self._mark(CREDENTIAL_MARKER)
        if type(value) is dict and frozenset(value) in _COLLISION_KEY_SETS:
            self.account.record("reference_marker_collision")
            return self._mark(COLLISION_MARKER)
        connection = any(is_connection_key(key) for key in cpath)
        if type(value) is dict:
            if connection:
                self.account.record("connection_string")
                return self._mark(CONNECTION_STRING_MARKER)
            canonical_keys = []
            for key in value:
                # H4: every key, canonical or not, gets the whole screen. A
                # finding withholds the whole mapping, except a key whose
                # only finding is a known secret: L5 projects it (H1).
                screened = screen(
                    str(key), self.known_secrets, position="key", path=tuple(cpath)
                )
                if not screened.kept and not screened.projectable:
                    self.account.record(screened.category)
                    return self._mark(screened.text)
                canonical_keys.append(context_key(str(key)))
            if value and depth >= MAX_DEPTH:
                self.account.depth_truncated += 1
                return self._mark(DEPTH_MARKER)
            return {
                key: self.redact(child, display + [str(key)], cpath + [canonical_key], depth + 1)
                for (key, child), canonical_key in zip(value.items(), canonical_keys)
            }
        if type(value) is list:
            if connection:
                self.account.record("connection_string")
                return self._mark(CONNECTION_STRING_MARKER)
            if value and depth >= MAX_DEPTH:
                self.account.depth_truncated += 1
                return self._mark(DEPTH_MARKER)
            # List elements are transparent: they inherit the holding key's path.
            return [
                self.redact(child, display, cpath, depth + 1, "list_item")
                for child in value
            ]
        if type(value) is str:
            return self._string(value, display, cpath, position)
        if value is None:
            # An include that was not read arrives as None; it is not a
            # connection string and carries nothing to withhold.
            return value
        if connection:
            self.account.record("connection_string")
            return self._mark(CONNECTION_STRING_MARKER)
        if type(value) in (bool, int, float):
            return value
        self.account.record("encoding")
        return self._mark(ENCODING_MARKER)

    def _mark(self, text: str) -> EngineeringMarker:
        # H3: L5 and rendering trust this marker by registry identity only.
        return self.registry.mint_marker(text)

    def _minted(self, marker: ReferenceMarker) -> ReferenceMarker:
        if marker.default_redacted:
            # The default is discarded here; only the fact is recorded.
            self.account.record("env_var_default")
        return marker

    def _string(
        self, value: str, display: list[str], cpath: list[str], position: str
    ) -> Any:
        marker = mint_reference(value, self.known_secrets, self.registry, tuple(cpath))
        if marker is not None:
            return self._minted(marker)
        if reference_like(value):
            self.account.record("reference_malformed")
            return self._mark(REFERENCE_MALFORMED_MARKER)
        if _INCLUDE.fullmatch(value):
            self._include(display)
        elif _INCLUDE_LIKE.match(value):
            self.account.record("include_malformed")
            return self._mark(INCLUDE_MALFORMED_MARKER)
        # H4: the uniform screen (rule A, marker look-alikes, C', connection
        # context with the R11 SQLite exemption from rule B only, and every
        # scanner on every form).
        screened = screen(value, self.known_secrets, position=position, path=tuple(cpath))
        if not screened.kept:
            self.account.record(screened.category)
            return self._mark(screened.text)
        # Visible values are emitted raw, never in canonical form.
        return value

    def _include(self, display: list[str]) -> None:
        # H1: the path is upstream key text, so it gets the key pipeline.
        self.account.includes.append(
            project_path(display, self.known_secrets, "include_path")
        )


def _count_nodes(value: Any) -> int:
    total = 0
    stack = [value]
    while stack:
        node = stack.pop()
        total += 1
        if type(node) is dict:
            stack.extend(node.values())
        elif type(node) is list:
            stack.extend(node)
    return total


def truncate_breadth_first(value: Any, cap: int = MAX_NODES) -> tuple[Any, int]:
    """Keep the first ``cap`` nodes in breadth-first order.

    Returns the kept tree and the number of omitted nodes. Children of one
    container are enqueued together, so omitted children are always a
    suffix of their container. It runs on the decoded upstream tree, before
    any redaction or minting (H2): its output is plain JSON data, so L4
    judges the truncated shapes and nothing it emits can be a marker.
    """

    total = _count_nodes(value)
    if total <= cap:
        return value, 0

    def shell(node: Any) -> Any:
        if type(node) is dict:
            return {}
        if type(node) is list:
            return []
        return node

    root = shell(value)
    kept = 1
    queue: deque[tuple[Any, Any]] = deque([(value, root)])
    while queue and kept < cap:
        source, target = queue.popleft()
        if type(source) is dict:
            for key, child in source.items():
                if kept >= cap:
                    break
                target[key] = shell(child)
                kept += 1
                queue.append((child, target[key]))
        elif type(source) is list:
            for child in source:
                if kept >= cap:
                    break
                target.append(shell(child))
                kept += 1
                queue.append((child, target[-1]))
    return root, total - kept


def _relabeled_count(before: Any, after: Any, registry: ReferenceMarkerRegistry) -> int:
    """Fields L4 already redacted that L5 replaced again under its own key rule.

    L5 keeps the tree shape, so a parallel walk finds them; each such field
    was counted once by L4 and must not be counted again. An L4 redaction is
    recognized by registry identity, never by marker text (H3).
    """

    if type(before) is dict and type(after) is dict:
        return sum(
            _relabeled_count(child, after[key], registry)
            for key, child in before.items()
            if key in after
        )
    if type(before) is list and type(after) is list:
        return sum(_relabeled_count(a, b, registry) for a, b in zip(before, after))
    return int(registry.emitted(before) and after is not before)


def render_markers(
    value: Any, registry: ReferenceMarkerRegistry, account: _Accounting
) -> Any:
    """Serialize minted markers after L5; nothing sanitizes after this.

    Only a marker this read's registry minted renders as a reference (H2)
    or as its redaction text (H3). Any other marker, and any plain mapping
    that has acquired a rendered marker's key set, is withheld: no
    transform can forge a reference or a redaction.
    """

    if type(value) is EngineeringMarker or isinstance(value, EngineeringMarker):
        if not registry.emitted(value) or not value.valid():
            account.record(MARKER_COLLISION_CATEGORY)
            return MARKER_COLLISION
        return value.text

    if type(value) is ReferenceMarker or isinstance(value, ReferenceMarker):
        if not registry.minted(value) or not value.valid():
            account.record("reference_marker_collision")
            return COLLISION_MARKER
        if value.kind == "secret":
            return {"secret_ref": value.name}
        rendered: dict[str, Any] = {"env_var_ref": value.name}
        if value.default_redacted:
            rendered["default_redacted"] = True
        return rendered
    if type(value) is dict:
        if frozenset(value) in _COLLISION_KEY_SETS:
            account.record("reference_marker_collision")
            return COLLISION_MARKER
        return {key: render_markers(child, registry, account) for key, child in value.items()}
    if type(value) is list:
        return [render_markers(child, registry, account) for child in value]
    return value


# ---------------------------------------------------------------------------
# The projection of one parsed value (HAMCP-642).

MAX_INCLUDE_LIMITATIONS = 16


@dataclass(frozen=True)
class ProjectedValue:
    """A parsed YAML value after truncation, the screen and the sanitizer."""

    value: Any
    redacted_field_count: int
    redaction_categories: tuple[str, ...]
    partial: bool
    limitations: tuple[str, ...]
    sanitization_failed: bool


def project_value(
    parsed: Any,
    yaml_path: str,
    *,
    known_secrets: tuple[str, ...] = (),
    max_string: int | None = None,
) -> ProjectedValue:
    """The reader's value pipeline, for every reader of a parsed tree.

    Truncation runs first on the parsed tree (H2), so the screen judges
    exactly the shapes that can be returned and work is bounded by the node
    cap. The key-path L4 walk follows, then the shared sanitizer with the
    reference markers preserved, then marker rendering. A reference is
    returned by name only; a value under a credential key never is.
    """

    registry = ReferenceMarkerRegistry()
    limitations: list[str] = []
    partial = False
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
            f"include_not_followed:{path}" for path in includes[:MAX_INCLUDE_LIMITATIONS]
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
    if sanitation.truncated_field_count:
        partial = True
        limitations.append(f"strings_truncated:{sanitation.truncated_field_count}")
    value = render_markers(sanitation.value, registry, account)
    redacted = account.redacted + sanitation.redacted_field_count - _relabeled_count(
        redacted_tree, sanitation.value, registry
    )
    categories = account.categories | set(sanitation.redaction_categories)
    return ProjectedValue(
        value=value,
        redacted_field_count=redacted,
        redaction_categories=tuple(sorted(categories)),
        partial=partial,
        limitations=tuple(limitations),
        sanitization_failed=sanitation.failed_closed,
    )


class SealFailed(Exception):
    """The final pass could not account for a body; the caller fails closed."""


BASE_SEAL_VOCABULARY = REDACTION_CATEGORIES | frozenset(FIELD_POSITIONS)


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
    (``BASE_SEAL_VOCABULARY`` plus the caller's own constants) is kept without
    the rules. Its text is the same for every configuration and upstream,
    so it cannot carry upstream, caller or configured text. The shared
    sanitizer also runs on the whole body and the walk is parallel to its
    output: a shape change fails the read, and a string it changed that the
    screen kept takes its value (defense in depth). A number or flag under
    a credential or connection key becomes a marker. Returns the sealed
    value and the count and categories of the changes.
    """

    if type(value) is not dict:
        raise SealFailed()
    vocabulary = BASE_SEAL_VOCABULARY | vocabulary
    # H3: no input text counts as already redacted; marker-shaped text is
    # replaced whole.
    result = sanitize_untrusted_data(
        value, known_secrets=known_secrets, identity_markers_only=True
    )
    if result.failed_closed:
        raise SealFailed()
    sealer = _Seal(
        known_secrets,
        vocabulary,
        min(result.redaction_categories, default="sanitization_failure"),
    )
    sealed = sealer.node(value, result.value, None, ())
    return sealed, sealer.account.redacted, set(sealer.account.categories)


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
                raise SealFailed()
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
                raise SealFailed()
            sealed: dict[str, Any] = {}
            for (key, child), (cleaned_key, cleaned_child) in zip(
                original.items(), cleaned.items()
            ):
                if type(key) is not str or type(cleaned_key) is not str:
                    raise SealFailed()
                child_position = position
                if position is None:
                    child_position = FIELD_POSITIONS.get(key)
                    if child_position is None:
                        raise SealFailed()
                shown = self.key(key, cleaned_key, path)
                if shown in sealed:
                    raise SealFailed()
                sealed[shown] = self.node(
                    child, cleaned_child, child_position, path + (context_key(key),)
                )
            return sealed
        if type(original) is list:
            if type(cleaned) is not list or len(cleaned) != len(original) or position is None:
                raise SealFailed()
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
        raise SealFailed()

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
