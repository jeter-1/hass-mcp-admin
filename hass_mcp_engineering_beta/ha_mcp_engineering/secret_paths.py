"""HAMCP-288: the configured ha-mcp secret path is never returned in any output.

The ``upstream_dashboard_mcp_url`` option (schema type ``password``) holds the
ha-mcp app's private URL. Its secret path component is a bearer credential:
anyone who can reach the app's port with it can use the app's Home Assistant
authority. Per-provider sanitization already replaces the exact derived values
inside that provider's own outputs; this module makes the secret path a
process-wide redaction that every Engineering output applies, in every form
the path can plausibly take on the way to that output:

* the exact text, alone or inside a full URL (8.5.0 ``/<secret>/mcp`` or the
  9.1 endpoint suffixes such as ``/<secret>/catalog/full``);
* URL percent-encoding of any character, with upper-, lower- or mixed-case
  hex digits, encoded any number of times (``%25`` repeated before the
  escape), which covers the encoded ``/`` forms ``%2F``, ``%2f``, ``%252F``;
* JSON escapes: ``\\uXXXX`` (any case) and ``\\/``, ``\\"``, ``\\\\``, nested
  to any depth (each serialization doubles the backslashes);
* any custom path ha-mcp's ``secret_path`` grammar and Engineering's parser
  accept, including a path spelled like an endpoint selector
  (``/readonly/mcp``) or one whose percent-decoding is shorter than the
  credential bound (``/%41%42%43/mcp``): every accepted value configures
  the redaction, so it is never silently off;
* the complete decoded path of a percent-encoded secret path, with its
  leading ``/``, however short its decoding (``/ABC`` of ``/%41%42%43``),
  matched only as a whole path: not where a word character or ``-``
  continues it, and never as a cut piece or a bare word;
* a secret path span that percent-decodes to nothing but ``/`` (``/%2F%2F%2F``)
  is refused by configuration validation (architect ruling 2026-11-07); if
  it reaches this module anyway, only its spelling as written is matched and
  nothing decoded is derived from it, so the endpoint suffix left after
  decoding (``/mcp``) never becomes a redaction anchor;
* likewise a percent-encoded secret path span (one that decoding changes)
  that decodes to nothing but endpoint route words (``/%2F%2Fmcp`` or
  ``/%6Dcp`` before ``/mcp``) is refused by configuration validation (Josh
  decisions 2026-11-07, the second limiting the first to encoded spans); if
  it reaches this module anyway, nothing decoded is derived from it and only
  its spelling as written is matched, so no endpoint route becomes a
  redaction anchor. An unencoded route-word span (``/readonly`` before
  ``/mcp``) is accepted and derived as before round 4;
* a fragment cut at a string or line boundary (a wrapped or truncated log
  line, a bounded upstream error), when at least ``MIN_BOUNDARY`` characters
  of a fragment remain at that edge and the text shows a cut (other text
  beside the piece, an adjacent line, or a cut mark).

HAMCP-859: outgoing text is also screened, configured or not, for the shape
of the path ha-mcp generates by default (``/private_`` and 22 token
characters). Two groups of functions, on purpose:

* exact value only, as before: ``spans``, ``redact``, ``contains`` and
  ``fragments``. The verdict on a record that is stored already rests on
  these, so the shape never changes it;
* the shape: ``generated_spans``, which the shared sanitizer adds to what it
  hides in new and outgoing text;
* exact value and shape: ``redact_tree`` (a reply), ``redact_lines`` and
  ``RedactingStream`` (the process log), ``contains_bytes`` and
  ``mask_bytes`` (every HTTP response).

A custom path Engineering was never given, and a piece of a generated path
without its beginning, still cannot be recognized, so a log source that
prints the app's own path is withheld (``is_withheld_addon_slug``).

The module has no Engineering imports, so every sanitizer, renderer and sink
can use it without an import cycle. It never logs, prints or returns a
fragment; ``fragment_count`` is the only diagnostic.
"""

from __future__ import annotations

import io
import json
import re
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import parse_qsl, unquote, urlsplit

# The endpoint suffixes the supported upstream route grammar appends to the
# secret path, matched only at the end of the path and only with something
# left before them. ha-mcp 9.1 ``EndpointSelectors`` (``http_transport.py``,
# exact case): ``/readonly``, ``/catalog/<mode>`` and
# ``/readonly/catalog/<mode>`` for the modes ``full`` and ``search``.
# Engineering's own endpoint convention appends ``/mcp`` (or the legacy
# ``/sse``; the parser in configuration.py compares those without case).
# The same words anywhere else (``/readonly/mcp``) are credential text.
SELECTOR_SUFFIXES = (
    ("readonly", "catalog", "full"),
    ("readonly", "catalog", "search"),
    ("catalog", "full"),
    ("catalog", "search"),
    ("readonly",),
)
ROUTE_SEGMENTS = frozenset({"mcp", "sse"})
# Every word of an endpoint suffix above, compared as the route grammar
# compares it: selector words in exact case, route segments without case.
SELECTOR_WORDS = frozenset(word for suffix in SELECTOR_SUFFIXES for word in suffix)
# The parser's own credential-segment bound (configuration.py).
MIN_FRAGMENT = 8
# A decoded secret path shorter than ``MIN_FRAGMENT`` is matched only where
# no word character or ``-`` continues it: ``/ABC`` in ``GET /ABC/mcp`` or
# ``path /ABC.``, not in ``/ABCD`` or ``/ABC-x``. In the byte pattern of the
# response guard ``\w`` is ASCII, so a non-ASCII continuation is masked
# (over-masking, never a miss).
_WHOLE_PATH_END = r"(?![\w\-])"
# A cut fragment is redacted when at least this many of its characters remain
# at a string or line edge; fewer than this many may remain visible.
MIN_BOUNDARY = 8
MARKER = "[REDACTED:token]"
# What may surround a cut fragment at an edge and still count as that edge:
# any run of characters that are not word characters or ``-`` (whitespace,
# quotes, brackets, punctuation, an ellipsis), or a truncation mark.
_LEAD = r"""(?:[^\w\-]){0,16}"""
_TRAIL = r"""(?:[^\w\-]|<truncated>|\[truncated\]){0,16}"""
# ha-mcp's generated paths start with this public prefix; a cut that leaves
# only the prefix visible reveals nothing and is not a cut fragment.
_PUBLIC_PREFIX = "private_"
_DECORATION_WINDOW = 16 * len("[truncated]")
# A cut needs evidence that something was cut: other text beside the piece
# (besides quotes, brackets and whitespace), an adjacent line, or a cut mark.
# A value that is nothing but a run of fragment characters is a different
# value, not a cut one; the fragment itself is matched whole regardless.
_CUT_MARK = re.compile(r"\.\.\.|\u2026|<truncated>|\[truncated\]")
_FRAME = " \t\r\n\f\v\"'`()[]{}<>"
# The same-length byte mask of the response guard keeps Content-Length valid.
MASK_BYTE = b"*"
# Slugs whose logs are the ha-mcp app's own: the app prints its secret path
# at startup, so its log source is withheld (HAMCP-288 item 2).
_HA_MCP_SLUG = re.compile(r"(?:\A|_)ha_mcp(?:_|\Z)")
WITHHELD_SOURCE_REASON = "upstream_secret_path_source_withheld"
WITHHELD_SOURCE_DETAIL = (
    "this source is the ha-mcp app's own log, which prints the app's private MCP path; "
    "Engineering cannot recognize a path it was not configured with (for example after "
    "rotation) or one split or cut across log lines, so the source is withheld whole"
)

# The path ha-mcp generates when none is set (9.2.0,
# ``homeassistant-addon/start.py``): ``"/private_" + secrets.token_urlsafe(16)``.
# Sixteen bytes are 22 base64url characters; the last one carries two bits,
# so it is one of ``AQgw``.
_SHAPE_LENGTH = 22
_SHAPE_LAST = frozenset("AQgw")
# A token cut at an edge is recognized from this many characters on.
_SHAPE_CUT = 12
# One token character as written, percent-encoded or as a JSON escape.
_TOKEN_HEX = r"(?:2[dD]|3[0-9]|[46][1-9a-fA-F]|[57][0-9aA]|5[fF])"
_TOKEN_CHAR = (
    r"(?:[A-Za-z0-9_\-]|%(?:25)*" + _TOKEN_HEX + r"|\\+u00" + _TOKEN_HEX + ")"
)
_TOKEN_ESCAPE = re.compile(r"(?:%(?:25)*|\\+u00)([0-9a-fA-F]{2})")
# The end of a cut token: a cut mark, or the end of the line or text behind
# at most a little decoration.
_SHAPE_EDGE = re.compile(
    r"(?:\.\.\.|\u2026|<truncated>|\[truncated\])"
    r"|(?:[^\w\-\n]|<truncated>|\[truncated\]){0,16}(?:\n|\Z)"
)


@dataclass(frozen=True)
class _State:
    fragments: tuple[str, ...] = ()
    text: re.Pattern[str] | None = None
    data: re.Pattern[bytes] | None = None
    head: re.Pattern[str] | None = None
    tail: re.Pattern[str] | None = None
    tail_window: int = 0
    generation: int = 0
    endpoint_slug: str | None = None


_LOCK = threading.Lock()
_STATE = _State()


def _hex(value: int) -> str:
    return "".join(
        f"[{digit.lower()}{digit.upper()}]" if digit.isalpha() else digit
        for digit in f"{value:02x}"
    )


def _unicode_escape(code: int) -> str:
    # One backslash, or any number: each JSON serialization doubles it.
    return r"\\+u" + "".join(
        f"[{digit.lower()}{digit.upper()}]" if digit.isalpha() else digit
        for digit in f"{code:04x}"
    )


def _char(char: str) -> str:
    """One character in every encoding this module recognizes."""

    forms = [re.escape(char)]
    encoded = char.encode("utf-8")
    forms.append("".join(f"%(?:25)*{_hex(byte)}" for byte in encoded))
    code = ord(char)
    if code <= 0xFFFF:
        forms.append(_unicode_escape(code))
    else:
        code -= 0x10000
        forms.append(_unicode_escape(0xD800 + (code >> 10)) + _unicode_escape(0xDC00 + (code & 0x3FF)))
    if char in '/"':
        # JSON escaping, nested any number of times.
        forms.append(r"\\+" + re.escape(char))
    elif char == "\\":
        forms.append(r"\\{2,}")
    return "(?:" + "|".join(forms) + ")"


def _sequence(text: str) -> str:
    return "".join(_char(char) for char in text)


def _entered(text: str) -> str:
    """``_sequence(text)``, its first character's backslash run entered only
    at the start of the run: a search costs one pass over a long run."""

    return _char(text[0]).replace(r"\\+", r"(?<!\\)\\+").replace(r"|\\{2,}", r"|(?<!\\)\\{2,}") + _sequence(text[1:])


def _shape_source() -> str:
    """The generated path: an optional slash (group 1), then the public
    prefix and the token (group 2). A run of backslashes is entered only at
    its start (``_entered``)."""

    slash = r"(/|(?<!\\)\\+/|%(?:25)*2[fF]|(?<!\\)\\+u002[fF])?"
    token = f"(?:{_TOKEN_CHAR}){{{_SHAPE_CUT},{_SHAPE_LENGTH}}}(?!{_TOKEN_CHAR})"
    return f"{slash}({_entered(_PUBLIC_PREFIX)}({token}))"


_SHAPE = re.compile(_shape_source())
_SHAPE_DATA = re.compile(_shape_source().encode("ascii"))
_SHAPE_PREFIX = re.compile(_entered(_PUBLIC_PREFIX))
# What the stream guard holds back for a generated path in a long line,
# counted as ``configure`` counts it for the configured one.
_SHAPE_WINDOW = 20 * (len("/" + _PUBLIC_PREFIX) + _SHAPE_LENGTH) + _DECORATION_WINDOW


def _generated(token: str, slash: bool) -> bool:
    """Whether the decoded ``token`` looks generated and not like a name.

    An uppercase letter is enough: Home Assistant's own ids and paths are
    lowercase. Without one (about 9 in a million tokens) the slash is
    required, and digits mixed into the letters, not a numbered name.
    """

    if any("A" <= char <= "Z" for char in token):
        return True
    return slash and len(re.findall(r"[0-9][a-z]", token)) > 1


def _whole_token(token: str, slash: bool) -> bool:
    return len(token) == _SHAPE_LENGTH and token[-1] in _SHAPE_LAST and _generated(token, slash)


def _shapes(value: str) -> list[tuple[int, int, int, int]]:
    """The generated ha-mcp paths of ``value``: a whole token anywhere, or
    after a slash one cut at the end of a line or text or at a cut mark.

    Each as ``(first, start, stop, last)``. ``start`` to ``stop``, without
    the slash, is what is replaced; ``first`` to ``last``, with the slash and
    the edge behind a cut token, is what it is recognized by.
    """

    if _PUBLIC_PREFIX not in value and "%" not in value and "\\" not in value:
        return []
    found = []
    for match in _SHAPE.finditer(value):
        token = _TOKEN_ESCAPE.sub(lambda item: chr(int(item[1], 16)), match[3])
        slash, last = match[1] is not None, match.end()
        if len(token) < _SHAPE_LENGTH:
            edge = _SHAPE_EDGE.match(value, last) if slash else None
            if edge is None or not _generated(token, slash):
                continue
            last = edge.end()
        elif not _whole_token(token, slash):
            continue
        found.append((match.start(), *match.span(2), last))
    return found


def _ended_shapes(value: str, found: list[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    """The generated paths of ``value`` with ``found`` masked: a configured
    value right behind a token hides where the token ends."""

    masked = list(value)
    for start, stop in found:
        masked[start:stop] = "*" * (stop - start)
    return _shapes("".join(masked)) if found else []


def _shape_spans(value: str) -> list[tuple[int, int]]:
    return [(start, stop) for _first, start, stop, _last in _shapes(value)]


def generated_spans(value: str, hidden: list[tuple[int, int]] = ()) -> list[tuple[int, int]]:
    """The generated ha-mcp paths of ``value``, whether or not a value is
    configured, also one whose token ends where a ``hidden`` part begins.

    For the finder of the shared sanitizer (HAMCP-859). It never decides
    about a record that is stored already.
    """

    if _PUBLIC_PREFIX not in value and "%" not in value and "\\" not in value:
        return []
    found = _shape_spans(value)
    if hidden:
        found.extend(shape[1:3] for shape in _ended_shapes(value, hidden))
    return found


def _bases(parts: list[str]) -> list[list[str]]:
    """The candidate secret paths of decoded ``parts``: the whole path, and
    the path without each endpoint suffix the route grammar allows, never
    stripped down to nothing."""

    found = [parts]
    for suffix in SELECTOR_SUFFIXES:
        if len(parts) > len(suffix) and tuple(parts[-len(suffix):]) == suffix:
            found.append(parts[: -len(suffix)])
            break
    for base in list(found):
        if len(base) > 1 and base[-1].lower() in ROUTE_SEGMENTS:
            found.append(base[:-1])
    return found


def _route_word(part: str) -> bool:
    """Whether the decoded component ``part`` is a word of an endpoint
    suffix the route grammar allows (``SELECTOR_WORDS``, ``ROUTE_SEGMENTS``)."""

    return part in SELECTOR_WORDS or part.lower() in ROUTE_SEGMENTS


def _span(raw_parts: list[str]) -> list[str]:
    """The secret path span of the raw (not yet decoded) non-empty path
    components ``raw_parts``: the path as written without the endpoint
    suffix ``_bases`` allows (a selector suffix at the end, then a route
    segment). Unlike ``_bases`` it may strip down to nothing: a path that is
    only an endpoint suffix has no span."""

    span = list(raw_parts)
    for suffix in SELECTOR_SUFFIXES:
        if len(span) >= len(suffix) and tuple(span[-len(suffix):]) == suffix:
            span = span[: -len(suffix)]
            break
    if span and span[-1].lower() in ROUTE_SEGMENTS:
        span = span[:-1]
    return span


def _decoded_span(raw_parts: list[str]) -> list[str] | None:
    """The components of the span of ``raw_parts`` after percent-decoding
    once and dropping ``/`` separators, or ``None`` when there is no span.

    ``/`` is the only separator: ``_derive`` decodes the path once with
    ``unquote`` and splits it on ``/`` alone, dropping empty components
    (``\\`` and a doubly encoded ``%252F`` are ordinary characters)."""

    span = _span(raw_parts)
    if not span:
        return None
    return [part for part in unquote("/".join(span)).split("/") if part]


def _separator_only(raw_parts: list[str]) -> bool:
    """Whether the span of ``raw_parts`` decodes to nothing but ``/``."""

    decoded = _decoded_span(raw_parts)
    return decoded is not None and not decoded


def _route_only(raw_parts: list[str]) -> bool:
    """Whether the span of ``raw_parts`` is percent-encoded (decoding it once
    changes it) and decodes to nothing but endpoint route words
    (``_route_word``), with or without ``/`` between them. An unencoded span
    is never route-only (Josh decision 2026-11-07): ``/readonly/mcp`` is
    accepted and derived as before round 4."""

    span = "/".join(_span(raw_parts))
    if unquote(span) == span:
        return False
    decoded = _decoded_span(raw_parts)
    return bool(decoded) and all(_route_word(part) for part in decoded)


def _path_parts(value: str | None) -> list[str] | None:
    try:
        path = urlsplit((value or "").strip()).path
    except ValueError:
        return None
    return [part for part in path.split("/") if part]


def separator_only_secret_path(value: str | None) -> bool:
    """HAMCP-288 round 4 (architect ruling 2026-11-07): whether the path of
    the configured upstream URL ``value`` carries a secret path span that
    percent-decodes to nothing but ``/`` separators (``/%2F%2F%2F/mcp``, any
    hex case, with or without raw ``/`` between the escapes). Configuration
    validation refuses such a value. A value ``urlsplit`` rejects is not
    separator-only (it is refused as malformed)."""

    parts = _path_parts(value)
    return parts is not None and _separator_only(parts)


def route_only_secret_path(value: str | None) -> bool:
    """HAMCP-288 round 4 (Josh decisions 2026-11-07): whether the path of the
    configured upstream URL ``value`` carries a percent-encoded secret path
    span that, after percent-decoding once and dropping ``/`` separators,
    holds nothing but endpoint route words (``/%2F%2Fmcp/mcp``,
    ``/%2F%2F%2F/%6Dcp/mcp``). Configuration validation refuses such a value.
    An unencoded span (``/readonly/mcp``, ``/mcp/mcp``) is not route-only; a
    path that is only an endpoint suffix has no span and is not route-only;
    a value ``urlsplit`` rejects is not route-only (refused as malformed)."""

    parts = _path_parts(value)
    return parts is not None and _route_only(parts)


def _longest_first(values) -> tuple[str, ...]:
    return tuple(sorted(set(values), key=lambda fragment: (-len(fragment), fragment)))


def _derive(value: str | None) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """``(fragments, credentials, whole_paths)`` of one configured upstream URL.

    ``credentials`` are the credential-position values: the decoded path
    without the endpoint suffix (so a custom multi-segment path is redacted
    whole) and each of its segments, whatever their spelling, the userinfo
    name and password and each query value, every one of at least
    ``MIN_FRAGMENT`` characters. They are matched whole and, when cut, at a
    string or line edge.

    ``fragments`` adds, for whole matches only, every other form in which an
    accepted value can be written: the decoded path with and without each
    endpoint suffix, with and without its leading ``/`` (ha-mcp's own
    ``secret_path`` literal is ``/`` plus at least seven characters, so a
    short credential is still matched with its ``/``), the raw path and each
    percent-encoded raw segment as configured (so a value whose decoding is
    shorter than the bound is still matched as written), the userinfo
    ``netloc``, the raw query and ``path?query``, and, when the URL carries
    userinfo or a query, the whole URL. A form that already contains a
    shorter fragment adds nothing and is dropped, so the host and the
    endpoint suffix around a matched credential stay readable.

    ``whole_paths`` holds the complete decoded secret path, with its leading
    ``/`` and without the endpoint suffix, when the configured path is
    percent-encoded, is spelled as ha-mcp's ``secret_path`` grammar allows
    (``/`` plus at least seven characters as written) and decodes to fewer
    than ``MIN_FRAGMENT`` characters. It is matched whole only, ended by
    ``_WHOLE_PATH_END``: never as a cut piece, never without its ``/``, and
    never as a known literal (``fragments`` does not hold it). The
    slash-prefixed raw spelling of such a path is a whole-match anchor too.

    A secret path span that decodes to nothing but ``/``, or an encoded one
    that decodes to nothing but endpoint route words (refused by
    configuration validation, ``separator_only_secret_path`` and
    ``route_only_secret_path``), derives nothing from its decoding, so no
    decoded base equal to an endpoint route is ever installed: no credential
    text and no whole path. Its spelling as written (always encoded) is
    still matched. An unencoded route-word span is derived as before round 4.

    A value that cannot be parsed is itself the fragment (fail closed).
    """

    candidate = (value or "").strip()
    if not candidate:
        return (), (), ()
    try:
        parsed = urlsplit(candidate)
        username = parsed.username
        password = parsed.password
    except ValueError:
        whole = (candidate,) if len(candidate) >= MIN_FRAGMENT else ()
        return whole, whole, ()
    # A segment whose ``/`` was percent-encoded decodes into several parts;
    # each part is a segment of its own as well as part of the whole path.
    parts = [part for part in unquote(parsed.path).split("/") if part]
    raw_parts = [part for part in parsed.path.split("/") if part]
    # Round 4: a span that decodes to nothing but ``/``, or an encoded span
    # that decodes to nothing but endpoint route words, keeps no decoded
    # base, so an endpoint route is never installed as an anchor. Both are
    # encoded, so their raw spelling below is matched as before.
    unanchorable = _separator_only(raw_parts) or _route_only(raw_parts)
    bases = _bases(parts) if parts and not unanchorable else []
    credential: list[str] = []
    if bases:
        base = min(bases, key=len)
        credential.append("/".join(base))
        credential.extend(base)
    for item in (username, password):
        if item:
            credential.extend((item, unquote(item)))
    if parsed.query:
        credential.extend(item for _key, item in parse_qsl(parsed.query, keep_blank_values=True))
    credentials = _longest_first(item for item in credential if len(item) >= MIN_FRAGMENT)

    anchors: list[str] = []
    for base in bases:
        joined = "/".join(base)
        anchors.extend((joined, "/" + joined))
    raw = parsed.path.strip("/")
    if raw:
        anchors.append(raw)
        anchors.extend(
            segment for segment in parsed.path.split("/")
            if segment and unquote(segment) != segment
        )
    whole_paths: list[str] = []
    if bases and raw_parts and unquote(parsed.path) != parsed.path:
        # The configured spelling of the secret path, without its endpoint
        # suffix, and its complete decoding (HAMCP-288 round 3).
        raw_base = "/" + "/".join(min(_bases(raw_parts), key=len))
        decoded_base = "/" + "/".join(min(bases, key=len))
        if len(raw_base) >= MIN_FRAGMENT:
            anchors.append(raw_base)
            if len(decoded_base) < MIN_FRAGMENT:
                whole_paths.append(decoded_base)
    if username is not None or password is not None:
        anchors.append(parsed.netloc)
    if parsed.query:
        anchors.extend((parsed.query, f"{parsed.path}?{parsed.query}"))
    if username is not None or password is not None or parsed.query:
        anchors.append(candidate)
    covered = re.compile("|".join(_sequence(item) for item in credentials)) if credentials else None
    kept = list(credentials)
    added: list[str] = []
    for anchor in sorted(set(anchors), key=lambda item: (len(item), item)):
        if len(anchor) < MIN_FRAGMENT or anchor in kept:
            continue
        if covered is not None and covered.search(anchor):
            continue
        if any(other in anchor for other in added):
            continue
        added.append(anchor)
    return _longest_first(kept + added), credentials, tuple(whole_paths)


def derive_fragments(value: str | None) -> tuple[str, ...]:
    """The secret parts of one configured upstream URL, longest first.

    Every value Engineering's parser and ha-mcp's ``secret_path`` grammar
    accept yields at least one fragment (see ``_derive``). The hostname,
    port and scheme of a path credential are not secret and are kept, so
    ordinary text naming the host survives.
    """

    return _derive(value)[0]


def _endpoint_slug(value: str | None) -> str | None:
    try:
        host = urlsplit((value or "").strip()).hostname
    except ValueError:
        return None
    if not host or "." in host:
        return None
    return host.replace("-", "_")


def configure(value: str | None) -> None:
    """Install the redaction for ``value`` (the configured upstream URL)."""

    global _STATE
    fragments, credentials, whole_paths = _derive(value)
    with _LOCK:
        generation = _STATE.generation + 1
        if not fragments:
            _STATE = _State(generation=generation, endpoint_slug=_endpoint_slug(value))
            return
        # Longest first, so a whole fragment wins over a short whole path it
        # starts with (``/ABC/mcp`` over ``/ABC``).
        # A match that ends with a backslash can end inside a run, and the
        # next one then starts there.
        anchors = (*fragments, *whole_paths)
        form = _sequence if any(item.endswith("\\") for item in anchors) else _entered
        alternation = "|".join(
            [form(fragment) for fragment in fragments]
            + [form(path) + _WHOLE_PATH_END for path in whole_paths]
        )
        # The cut-edge rule applies to credential-position values only: a cut
        # host or route word is not a cut credential.
        prefixes = sorted(
            {fragment[:length] for fragment in credentials
             for length in range(MIN_BOUNDARY, len(fragment))
             if fragment[:length] != _PUBLIC_PREFIX},
            key=lambda item: (-len(item), item),
        )
        suffixes = sorted(
            {fragment[start:] for fragment in credentials
             for start in range(1, len(fragment) - MIN_BOUNDARY + 1)},
            key=lambda item: (-len(item), item),
        )
        text = re.compile(alternation)
        data = re.compile(alternation.encode("utf-8"))
        head = re.compile(
            _LEAD + "(" + "|".join(_sequence(item) for item in suffixes) + ")"
        ) if suffixes else None
        tail = re.compile(
            "(" + "|".join(_sequence(item) for item in prefixes) + ")" + _TRAIL + r"\Z"
        ) if prefixes else None
        # A cut prefix in its longest encoded form (a doubly percent-encoded
        # four-byte character is twenty characters) plus its decoration; a
        # deeper encoding at an edge is not recognized as cut. The stream
        # guard holds this much text back when it bounds a long line.
        window = 20 * max(len(fragment) for fragment in fragments) + _DECORATION_WINDOW
        _STATE = _State(fragments, text, data, head, tail, window, generation, _endpoint_slug(value))


def reset() -> None:
    """Remove the redaction (tests only)."""

    configure(None)


def generation() -> int:
    return _STATE.generation


def configured() -> bool:
    """Whether outgoing text has to be screened: always (HAMCP-859). A
    generated path is recognized with no upstream URL configured."""

    return True


def fragment_count() -> int:
    return len(_STATE.fragments)


def fragments() -> tuple[str, ...]:
    """The exact configured fragments, for callers that pass literal known
    secrets on. Never the generated shape, which is no literal."""

    return _STATE.fragments


def contains(value: str) -> bool:
    """True when ``value`` holds a whole fragment or a cut one at its edge.
    The configured value only, like ``spans``."""

    return bool(spans(value))


def contains_bytes(value: bytes) -> bool:
    """True when ``mask_bytes`` would change ``value``."""

    return mask_bytes(value) != value


def spans(
    value: str, *, per_line: bool = False, cut_before: bool = False, cut_after: bool = False,
) -> list[tuple[int, int]]:
    """The merged ``(start, end)`` spans of ``value`` to replace, in order.

    Every whole fragment in any recognized encoding, and a cut fragment of
    at least ``MIN_BOUNDARY`` characters at the start or end of ``value``
    (with ``per_line``, of each line, a CR terminator excluded), where
    surrounding whitespace, quotes, brackets, punctuation, an ellipsis or a
    truncation mark do not move the edge. A cut is recognized only with
    evidence of one: other text beside the piece (besides quotes, brackets
    and whitespace), an adjacent line on the cut side (with ``per_line``),
    or a cut mark (``...``, an ellipsis, a truncation mark). A value that is
    only a short run of fragment characters (a trace trigger ``synthetic``
    beside a configured ``synthetic-...`` path) is ordinary text. A span
    never contains a line break, because no fragment contains whitespace.
    ``cut_before`` and ``cut_after`` say the caller itself cut ``value`` from
    text before or after it (the stream guard bounding a long line), which
    is evidence of a cut at the first line's start or the last line's end.

    Only the configured value is found. The verdict on a record that is
    stored already rests on this, and the generated shape must not change it
    (HAMCP-859); ``generated_spans`` and ``_outgoing`` add the shape. A span that overlaps a generated path covers it whole
    (``_widened``): what is left of the path would not be recognized later.
    """

    state = _STATE
    if state.text is None or type(value) is not str or not value:
        return []
    found = [match.span() for match in state.text.finditer(value) if match.end() > match.start()]
    if per_line:
        bounds = []
        position = 0
        for line in value.split("\n"):
            stop = position + len(line)
            bounds.append((position, stop - 1 if line.endswith("\r") else stop))
            position = stop + 1
    else:
        bounds = [(0, len(value))]
    last = len(bounds) - 1
    for index, (start, stop) in enumerate(bounds):
        if stop <= start:
            continue
        if state.head is not None:
            match = state.head.match(value, start, stop)
            if match and (
                index > 0
                or cut_before
                or _CUT_MARK.search(value, start, match.start(1))
                or value[match.end(1):stop].strip(_FRAME)
            ):
                found.append(match.span(1))
        if state.tail is not None:
            match = state.tail.search(value, max(start, stop - state.tail_window), stop)
            if match and (
                index < last
                or cut_after
                or _CUT_MARK.search(value, match.end(1), stop)
                or value[start:match.start(1)].strip(_FRAME)
            ):
                found.append(match.span(1))
    return _widened(value, _merge(found)) if found else []


def _widened(value: str, found: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """``found`` (merged) with every generated path one of them overlaps, by
    any character the path is recognized by, or ends."""

    shapes = _shapes(value)
    known = set(shapes)
    whole = [shape[1:3] for shape in _ended_shapes(value, found) if shape not in known]
    index = 0
    for first, start, stop, last in shapes:
        while index < len(found) and found[index][1] <= first:
            index += 1
        if index < len(found) and found[index][0] < last:
            whole.append((start, stop))
    return _merge(found + whole) if whole else found


def _merge(found: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, stop in sorted(found):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def _outgoing(value: str, **edges: bool) -> str:
    """``value`` as it may leave: the configured value (``spans`` with
    ``edges``) and every generated path replaced by the marker."""

    if type(value) is not str or not value:
        return value
    found = _merge(spans(value, **edges) + _shape_spans(value))
    return _replace(value, found) if found else value


def _replace(value: str, found: list[tuple[int, int]]) -> str:
    output: list[str] = []
    position = 0
    for start, stop in found:
        output.append(value[position:start])
        output.append(MARKER)
        position = stop
    output.append(value[position:])
    return "".join(output)


def redact(value: str) -> str:
    """``value`` with every recognized form of the configured value, and a cut
    one at its edge, replaced."""

    found = spans(value)
    return _replace(value, found) if found else value


def redact_lines(value: str, *, cut_before: bool = False, cut_after: bool = False) -> str:
    """``value`` as the process log may show it: the edge rule at every line
    edge, and the generated shape; line breaks are kept."""

    return _outgoing(value, per_line=True, cut_before=cut_before, cut_after=cut_after)


def mask_bytes(value: bytes) -> bytes:
    """Same-length mask of every whole fragment and every whole generated
    path, so framing stays valid."""

    state = _STATE
    masked = value
    if state.data is not None:
        masked = state.data.sub(lambda match: MASK_BYTE * len(match[0]), value)
    if _PUBLIC_PREFIX.encode("ascii") not in value and b"%" not in value and b"\\" not in value:
        return masked
    # In ``value`` as it came, where no masked piece hides the rest of a path,
    # and masked, where a configured value ends the token before it.
    found = []
    for text in (value,) if masked == value else (value, masked):
        for match in _SHAPE_DATA.finditer(text):
            token = _TOKEN_ESCAPE.sub(lambda item: chr(int(item[1], 16)), match[3].decode("ascii"))
            if _whole_token(token, match[1] is not None):
                found.append(match.span(2))
    if not found:
        return masked
    output = bytearray(masked)
    for start, stop in found:
        output[start:stop] = MASK_BYTE * (stop - start)
    return bytes(output)


def redact_tree(value: Any) -> Any:
    """``value`` with every string and mapping key as it may leave
    (``_outgoing``); other values kept."""

    if not may_change(value):
        return value
    return _redact_tree(value, 0)


def may_change(value: Any) -> bool:
    """False only when ``redact_tree`` keeps every string of ``value``."""

    return _STATE.text is not None or _may_hold_shape(value)


def _may_hold_shape(value: Any) -> bool:
    """False only when no string of ``value`` holds the public prefix in any
    recognized spelling. One serialization is much cheaper than the walk,
    and an escape it adds only lengthens a backslash run."""

    try:
        text = value if type(value) is str else json.dumps(value, default=str)
    except (TypeError, ValueError, RecursionError):
        return True
    return _SHAPE_PREFIX.search(text) is not None


def _redact_tree(value: Any, depth: int) -> Any:
    if isinstance(value, str):
        # A str subclass renders as its text; it is replaced only if changed.
        text = str.__getitem__(value, slice(None))
        safe = _outgoing(text)
        return value if safe == text else safe
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth > 200:
        return MARKER
    if isinstance(value, dict):
        return {
            (_outgoing(key) if type(key) is str else key): _redact_tree(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_tree(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_tree(item, depth + 1) for item in value)
    # Rendered with ``default=str``: the text it would render, redacted.
    text = str(value)
    safe = _outgoing(text)
    return value if safe == text else safe


def is_withheld_addon_slug(slug: str | None) -> bool:
    """True for an add-on slug whose log is the ha-mcp app's own.

    The store slug ``ha_mcp`` with any repository prefix or variant suffix
    (``<repo>_ha_mcp``, ``ha_mcp_dev``), and the slug the configured
    endpoint's Supervisor DNS name names. Withheld whether or not a URL is
    configured: the app prints its own path either way.
    """

    if type(slug) is not str or not slug:
        return False
    normalized = slug.replace("-", "_")
    if _HA_MCP_SLUG.search(normalized):
        return True
    return _STATE.endpoint_slug is not None and normalized == _STATE.endpoint_slug


def _clear(split: int, regions: list[tuple[int, int]]) -> int:
    """The last place up to ``split`` inside no region, or the first one
    behind it when a region starts the text."""

    place = split
    for start, stop in sorted(regions, reverse=True):
        if start < place < stop:
            place = start
    if place > 0:
        return place
    for start, stop in sorted(regions, key=lambda region: region[1]):
        if start < split < stop:
            split = stop
    return split


class RedactingStream(io.TextIOBase):
    """A text stream that redacts each complete line before writing it.

    Every log handler, ``print`` and the interpreter's own tracebacks write
    through ``sys.stdout``/``sys.stderr``; the add-on's container log (and so
    the host journal) receives only what this stream lets through. Text is
    held until its line ends, so a fragment written in pieces is still seen
    whole. A line longer than ``MAX_PENDING`` is written in bounded pieces:
    the last ``tail_window`` characters (enough for any whole fragment in
    its recognized encodings) stay held, the split never falls inside a
    matched fragment or a generated path and its slash, and the stream
    remembers that it cut the line, so the edge rule applies on both sides of
    its own cut.
    """

    MAX_PENDING = 64 * 1024

    def __init__(self, target: Any) -> None:
        super().__init__()
        self._target = target
        self._pending = ""
        # True while the held text continues a line this stream already cut.
        self._cut = False
        self._lock = threading.RLock()

    @property
    def target(self) -> Any:
        return self._target

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return getattr(self._target, "encoding", "utf-8")

    @property
    def errors(self) -> str | None:  # type: ignore[override]
        return getattr(self._target, "errors", None)

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return bool(getattr(self._target, "isatty", lambda: False)())

    def fileno(self) -> int:
        return self._target.fileno()

    def write(self, text: str) -> int:
        if type(text) is not str:
            text = str(text)
        with self._lock:
            self._pending += text
            cut = self._pending.rfind("\n")
            if cut >= 0:
                ready, self._pending = self._pending[: cut + 1], self._pending[cut + 1:]
                self._target.write(redact_lines(ready, cut_before=self._cut))
                self._cut = False
            while len(self._pending) > self.MAX_PENDING:
                self._emit_bounded()
        return len(text)

    def _emit_bounded(self) -> None:
        """Write the start of an over-long held line, keeping its tail held."""

        text = self._pending
        state = _STATE
        hold = min(max(state.tail_window, _SHAPE_WINDOW), self.MAX_PENDING // 2)
        whole = [match.span() for match in state.text.finditer(text)] if state.text is not None else []
        shapes = _shapes(text) + _ended_shapes(text, whole)
        split = _clear(len(text) - hold, whole + [(first, stop) for first, _start, stop, _last in shapes])
        ready, self._pending = text[:split], text[split:]
        found = spans(ready, per_line=True, cut_before=self._cut, cut_after=bool(self._pending))
        # Generated paths as the whole text shows them: the part alone does
        # not show what a token is followed by.
        found = _merge(found + [(start, stop) for _first, start, stop, _last in shapes if stop <= split])
        self._target.write(_replace(ready, found))
        self._cut = True

    def flush(self) -> None:
        # A partial line stays held: it may be the start of a fragment.
        with self._lock:
            flush = getattr(self._target, "flush", None)
            if flush is not None:
                flush()

    def drain(self) -> None:
        with self._lock:
            ready, self._pending = self._pending, ""
            if ready:
                # A held partial line written at exit may be the start of a
                # fragment whose remainder never arrives.
                self._target.write(redact_lines(ready, cut_before=self._cut, cut_after=True))
            self._cut = False
            self.flush()

    def close(self) -> None:  # pragma: no cover - interpreter shutdown
        self.drain()


def install_stream_guard() -> None:
    """Route ``sys.stdout`` and ``sys.stderr`` through ``RedactingStream``.

    Called once at startup, before any log handler binds a stream. Idempotent.
    """

    import atexit

    for name in ("stdout", "stderr"):
        current = getattr(sys, name)
        if current is None or isinstance(current, RedactingStream):
            continue
        guarded = RedactingStream(current)
        setattr(sys, name, guarded)
        atexit.register(guarded.drain)


class ResponseGuard:
    """ASGI wrapper: the last-resort same-length mask of every response.

    Tool results, errors and gateway envelopes are redacted where they are
    rendered; this guard masks any whole fragment still present in a header
    value or body chunk of any response the wrapped application sends. It
    cannot see a fragment split across two body chunks (rendered responses
    are redacted before they are chunked).
    """

    def __init__(self, app: Callable) -> None:
        self.app = app

    def __getattr__(self, name: str) -> Any:
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        async def guarded_send(message):
            kind = message.get("type")
            if kind == "http.response.start" and configured():
                headers = [
                    (name, mask_bytes(value)) for name, value in message.get("headers", [])
                ]
                message = {**message, "headers": headers}
            elif kind == "http.response.body":
                body = message.get("body", b"")
                if body and contains_bytes(body):
                    message = {**message, "body": mask_bytes(body)}
            await send(message)

        return await self.app(scope, receive, guarded_send)
