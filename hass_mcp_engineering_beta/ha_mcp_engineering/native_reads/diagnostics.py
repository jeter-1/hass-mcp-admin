"""Opt-in Core diagnostics downloads, sanitized whole and paged by path (HAMCP-711).

``list_config_entries`` with ``include_diagnostics`` reads one config entry's
diagnostics (and ``list_devices``, through the same block, one device's).
Core serves the download only on REST, only to an admin token
(``diagnostics/__init__.py`` ``DownloadDiagnosticsView``, ``require_admin``),
and each integration redacts its own payload (``**REDACTED**``), so redaction
is not uniform. Engineering therefore sanitizes the whole payload with the
shared sanitizer before any of it is shown, then returns one window of it.

The shared sanitizer has no PIN class and withholds URL userinfo for http(s)
only (HAMCP-545 closes that gap there, in 2.18). A diagnostics-local pass runs
after it (R713-01): every value and every key under a PIN/code/passcode-style
key, the userinfo of a URL of any scheme in any mix of percent-encoding, and
the value of a PIN-, code- or password-style URL parameter, in keys and values,
become Engineering markers. Text is cut to ``MAX_DIAGNOSTICS_TEXT`` only after both passes, so no
cut can split a credential the passes would have found.

The window is like ha-mcp's ``diagnostics_data_path`` with offset and limit:
``path`` is a JSON Pointer (RFC 6901) into the sanitized payload, so a key
with a dot in it is still reachable. The value at ``path`` is shown whole
when it fits the reply; a list or a mapping is shown from ``offset`` for as
many entries as fit (at most ``limit``), and ``next_offset`` names the next
page. An entry too large for any reply is not cut: it is named in
``omitted`` with its kind, size and length, and its own path reads it.
``payload_sha256`` is the sanitized payload's digest, so a caller paging
through it can see that the payload changed between pages.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable
from urllib.parse import unquote

from .. import paging
from ..sanitization import REDACTION_MARKER, TRUNCATION_SUFFIX, sanitize_untrusted_data
from ..search import core_contracts as core
from . import contracts as c


# Diagnostics text (a firmware string, a node dump) is kept to this length;
# a longer string or key is shortened after both redaction passes and counted
# as truncated.
MAX_DIAGNOSTICS_TEXT = c.MAX_REGISTRY_TEXT
# The marker Core's ``async_redact_data`` writes (``diagnostics/const.py:7``).
CORE_REDACTED = "**REDACTED**"
# The closed reasons of an ``unavailable`` block. ``admin_required`` is Core's
# 401 or 403 for a non-admin token.
UNAVAILABLE_REASONS = frozenset({
    "admin_required", "diagnostics_not_available", "path_not_found", "offset_out_of_range",
    "sanitization_failed", "authority_unavailable", "invalid_arguments",
    *core.UNAVAILABLE_REASONS,
}) - {"permission_failure"}
PARTIAL_REASONS = frozenset({
    "redacted_by_policy",   # a redaction pass withheld text somewhere in the payload
    "truncated_text",       # text was shortened somewhere in the payload
    "field_drift",          # the payload has a top-level key Core 2026.12.2 does not write
    "entries_omitted",      # an entry too large for any reply is named in ``omitted``
})
_WORST_OFFSET = 10 ** 12  # sizes the head as if ``next_offset`` were this long

# R713-01, the local pass. A key is split into lowercase word tokens
# (``alarmPin`` and ``alarm_pin`` both give ``alarm``, ``pin``). It names a
# credential when a token is PIN-like, or when it is a bare ``code``/``codes``
# or a code with a qualifier that makes it a secret (``user_code``,
# ``access_code``). ``code_format``, ``error_code``, ``code_arm_required`` and
# the like name no secret and are kept.
PIN_CATEGORY = "pin"
URL_CREDENTIALS_CATEGORY = "url_credentials"
PASSWORD_CATEGORY = "password"
_KEY_TOKEN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_PIN_TOKENS = frozenset({"pin", "pins", "pincode", "pincodes", "passcode", "passcodes", "passkey",
                         "otp", "totp"})
_CODE_TOKENS = frozenset({"code", "codes"})
_CODE_QUALIFIERS = frozenset({"access", "admin", "alarm", "auth", "door", "entry", "guest", "keypad", "lock",
                              "master", "pairing", "pass", "pin", "secret", "security", "setup", "unlock",
                              "user", "verification"})
# Userinfo of a URL of any scheme, in any mix of percent-encoding (R713-01,
# Cursor-R713-03): "://" with each of its characters plain or encoded, as
# ``quote(url)`` (``%3A//``), ``quote(url, safe="/:")`` and a fully encoded URL
# write it, then the authority, which ends at the first "/", "?", "#" or space,
# plain or encoded. The userinfo is the authority up to its LAST "@" or "%40",
# so a password holding an "@" is withheld whole; an "@" in the path, query or
# fragment is outside the authority and is kept. The scheme is not read, so one
# glued to other text is covered too.
_URL_USERINFO = re.compile(r"(?i)((?::|%3A)(?:/|%2F){2})((?:(?!%2F|%3F|%23)[^/?#\s])+)(@|%40)")
# A URL parameter, after "?", "&", "#" or ";" (plain or encoded) and before
# "=" (plain or encoded); its value runs to the next separator. The shared
# sanitizer withholds token, password and key parameters; this pass adds the
# names ``credential_key`` takes and the short password names.
_URL_PARAMETER = re.compile(
    r"(?i)((?:[?&#;]|%3F|%26|%23|%3B)((?:[A-Za-z0-9_.~-]|%5F)+)(?:=|%3D))((?:(?!%26|%23|%3B)[^&#;\s])+)")
_PASSWORD_PARAMETERS = frozenset({"pass", "pwd", "passwd", "passphrase", "password"})


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


def path_segments(path: str) -> tuple[str, ...]:
    """The unescaped segments of a JSON Pointer ``contracts.DIAGNOSTICS_PATH``
    accepted: "" is the whole payload; "~1" is "/" and "~0" is "~"."""

    if path == "":
        return ()
    return tuple(part.replace("~1", "/").replace("~0", "~") for part in path[1:].split("/"))


def _resolve(value: Any, segments: tuple[str, ...]) -> tuple[bool, Any]:
    for segment in segments:
        if type(value) is dict and segment in value:
            value = value[segment]
        elif (type(value) is list and segment.isdigit() and segment.isascii()
              and (segment == "0" or not segment.startswith("0")) and int(segment) < len(value)):
            value = value[int(segment)]
        else:
            return False, None
    return True, value


def credential_key(key: Any) -> bool:
    """True when ``key`` names a PIN, passcode or secret code (R713-01)."""

    if type(key) is not str:
        return False
    tokens = {token.lower() for token in _KEY_TOKEN.findall(key)}
    if tokens & _PIN_TOKENS:
        return True
    return bool(tokens & _CODE_TOKENS) and (tokens <= _CODE_TOKENS or bool(tokens & _CODE_QUALIFIERS))


def _unique(key: str, taken: set) -> str:
    """``key``, or ``key`` with the first free " (n)" suffix: two keys that
    redact or cut alike both stay."""

    if key not in taken:
        return key
    n = 2
    while f"{key} ({n})" in taken:
        n += 1
    return f"{key} ({n})"


def _withheld(item: Any) -> bool:
    """A value already withheld by Core or the shared sanitizer, or one that
    discloses nothing (a flag, null, empty text)."""

    if type(item) is str:
        return item == "" or item == CORE_REDACTED or REDACTION_MARKER.fullmatch(item) is not None
    return type(item) not in (int, float)


def redact_credentials(value: Any) -> tuple[Any, int, set]:
    """``value`` with PIN-style values, URL userinfo of any scheme and
    PIN-, code- or password-style URL parameters withheld, with the count of
    fields withheld and their categories (R713-01).

    A value under a credential key is withheld wherever it sits below it, in
    lists and mappings alike; numbers too. So is every key below it, since a
    mapping there may be keyed by the PIN itself (``{"pins": {"739284":
    true}}``); each entry stays, under its own marker. Other keys are scanned
    like values.
    """

    categories: set = set()
    count = 0

    def scrub(text: str) -> str:
        nonlocal count
        found = False

        def userinfo(match: re.Match) -> str:
            nonlocal found
            if REDACTION_MARKER.fullmatch(match.group(2)):
                return match.group(0)
            found = True
            categories.add(URL_CREDENTIALS_CATEGORY)
            return f"{match.group(1)}[REDACTED:{URL_CREDENTIALS_CATEGORY}]{match.group(3)}"

        def parameter(match: re.Match) -> str:
            nonlocal found
            name = unquote(match.group(2))
            category = (PIN_CATEGORY if credential_key(name)
                        else PASSWORD_CATEGORY if name.lower() in _PASSWORD_PARAMETERS else None)
            if category is None or REDACTION_MARKER.fullmatch(match.group(3)):
                return match.group(0)
            found = True
            categories.add(category)
            return f"{match.group(1)}[REDACTED:{category}]"

        text = _URL_USERINFO.sub(userinfo, text)
        text = _URL_PARAMETER.sub(parameter, text)
        if found:
            count += 1
        return text

    def walk(item: Any, secret: bool) -> Any:
        nonlocal count
        if type(item) is dict:
            out: dict = {}
            taken = set(item)
            for key, inner in item.items():
                if secret and not _withheld(key):
                    count += 1
                    categories.add(PIN_CATEGORY)
                    new = _unique(f"[REDACTED:{PIN_CATEGORY}]", taken | set(out))
                else:
                    new = scrub(key) if type(key) is str else key
                    if new != key:
                        new = _unique(new, taken | set(out))
                out[new] = walk(inner, secret or credential_key(key))
            return out
        if type(item) is list:
            return [walk(inner, secret) for inner in item]
        if secret and not _withheld(item):
            count += 1
            categories.add(PIN_CATEGORY)
            return f"[REDACTED:{PIN_CATEGORY}]"
        return scrub(item) if type(item) is str else item

    return walk(value, False), count, categories


def _cut(value: Any) -> tuple[Any, int]:
    """``value`` with every string and key longer than ``MAX_DIAGNOSTICS_TEXT``
    shortened, after both redaction passes, and the count shortened."""

    count = 0

    def cut(text: str) -> str:
        nonlocal count
        if len(text) <= MAX_DIAGNOSTICS_TEXT:
            return text
        count += 1
        return text[:MAX_DIAGNOSTICS_TEXT] + TRUNCATION_SUFFIX

    def walk(item: Any) -> Any:
        if type(item) is dict:
            out: dict = {}
            taken = set(item)
            for key, inner in item.items():
                new = cut(key) if type(key) is str else key
                if new != key:
                    new = _unique(new, taken | set(out))
                out[new] = walk(inner)
            return out
        if type(item) is list:
            return [walk(inner) for inner in item]
        return cut(item) if type(item) is str else item

    return walk(value), count


def _core_redacted(value: Any) -> int:
    count, stack = 0, [value]
    while stack:
        item = stack.pop()
        if type(item) is dict:
            stack.extend(item.values())
        elif type(item) is list:
            stack.extend(item)
        elif item == CORE_REDACTED:
            count += 1
    return count


def _kind(value: Any) -> str:
    return "object" if type(value) is dict else "array" if type(value) is list else "scalar"


def _stub(at: Any, value: Any) -> dict:
    return {"at": at, "kind": _kind(value), "size": len(value) if type(value) in (dict, list) else None,
            "chars": len(_compact(value))}


def unavailable(reason: str, entry_id: str, device_id: str | None, sources=()) -> dict:
    if reason == "permission_failure":
        reason = "admin_required"
    if reason not in UNAVAILABLE_REASONS:
        reason = "source_unavailable"
    return {"status": "unavailable", "reason": reason, "entry_id": entry_id, "device_id": device_id,
            "sources": [dict(source) for source in sources]}


def _window(target: Any, offset: int, limit: int | None, room: int, head: dict, feature: str) -> dict:
    """``head`` with the window of ``target`` from ``offset`` that fits ``room``."""

    kind = _kind(target)
    keys = list(target) if kind == "object" else None
    total = len(target) if kind != "scalar" else 1
    empty = {} if kind == "object" else [] if kind == "array" else None
    base = len(_compact({**head, "kind": kind, "total": total, "offset": offset, "value": empty, "omitted": [],
                         "next_offset": _WORST_OFFSET}))
    if base > room:
        raise paging.page_exceeds_limit(feature)
    if kind == "scalar":
        fits = len(_compact(target)) - len(_compact(None)) <= room - base
        return {**head, "kind": kind, "total": 1, "offset": 0, "value": target if fits else None,
                "omitted": [] if fits else [_stub(None, target)], "next_offset": None}

    end = total if limit is None else min(total, offset + limit)
    free, value, omitted, at = room - base, empty, [], offset
    while at < end:
        item = target[keys[at]] if kind == "object" else target[at]
        cost = len(_compact(item)) + 1 + (len(_compact(keys[at])) + 1 if kind == "object" else 0)
        if cost <= free:
            if kind == "object":
                value[keys[at]] = item
            else:
                value.append(item)
            free -= cost
        elif cost <= room - base:
            break  # it fits an empty window: the next page starts with it
        else:
            stub = _stub(keys[at] if kind == "object" else at, item)
            # An omitted list item keeps its place as null; ``omitted`` names it.
            stub_cost = len(_compact(stub)) + 1 + (len("null,") if kind == "array" else 0)
            if stub_cost > free:
                break
            omitted.append(stub)
            if kind == "array":
                value.append(None)
            free -= stub_cost
        at += 1
    if at == offset and offset < end:
        raise paging.page_exceeds_limit(feature)  # never a page that does not advance
    return {**head, "kind": kind, "total": total, "offset": offset, "value": value, "omitted": omitted,
            "next_offset": at if at < total else None}


async def read_block(session_factory: Callable[[tuple], Any], entry_id: str, device_id: str | None, *,
                     path: str, offset: int, limit: int | None, known_secrets: tuple, room: int,
                     feature: str) -> dict:
    """The ``diagnostics`` block of one opted-in call, at most ``room`` long.

    One read through its own ``CoreReadSession``, once, never retried. Every
    failure is a typed ``unavailable`` block with a closed reason; the rows
    beside it are served either way. Redaction counts cover the whole
    payload, not only the window.
    """

    name = "config_entry_diagnostics" if device_id is None else "device_diagnostics"
    try:
        session = session_factory((name,))
        result = await session.diagnostics(entry_id, device_id)
    except core.CoreReadError as error:
        return unavailable(error.reason, entry_id, device_id)
    if result.status == core.UNAVAILABLE:
        return unavailable(result.reason, entry_id, device_id, session.sources)
    # Shared sanitizer, then the local credential pass, then the cut: the
    # whole payload, before any window of it is chosen.
    clean = sanitize_untrusted_data(result.value, known_secrets=tuple(known_secrets), max_string=None)
    if clean.failed_closed or type(clean.value) is not dict:
        return unavailable("sanitization_failed", entry_id, device_id, session.sources)
    try:
        redacted, local_count, local_categories = redact_credentials(clean.value)
        payload, truncated = _cut(redacted)
    except RecursionError:
        return unavailable("sanitization_failed", entry_id, device_id, session.sources)
    redacted_count = clean.redacted_field_count + local_count
    found, target = _resolve(payload, path_segments(path))
    if not found:
        return unavailable("path_not_found", entry_id, device_id, session.sources)
    if offset > (len(target) if type(target) in (dict, list) else 0):
        return unavailable("offset_out_of_range", entry_id, device_id, session.sources)

    reasons = set(result.partial) & {"field_drift"}
    if redacted_count:
        reasons.add("redacted_by_policy")
    if truncated:
        reasons.add("truncated_text")
    text = _compact(payload)
    head = {
        "status": None, "reason": None, "partial_reasons": None,
        "entry_id": entry_id, "device_id": device_id, "path": path,
        "payload_sha256": hashlib.sha256(text.encode()).hexdigest(), "payload_chars": len(text),
        "redaction": {
            "redacted_field_count": redacted_count,
            "categories": sorted(set(clean.redaction_categories) | local_categories),
            "truncated_field_count": truncated,
            "core_redacted_field_count": _core_redacted(result.value),
        },
        "sources": [dict(source) for source in session.sources],
    }
    # The head is sized with its longest status and every reason named.
    sizing = {**head, "status": "complete", "partial_reasons": sorted(PARTIAL_REASONS)}
    block = _window(target, offset, limit, room, sizing, feature)
    if block["omitted"]:
        reasons.add("entries_omitted")
    block.update(status="partial" if reasons else "complete", partial_reasons=sorted(reasons))
    if len(_compact(block)) > room:
        raise paging.page_exceeds_limit(feature)
    return block
