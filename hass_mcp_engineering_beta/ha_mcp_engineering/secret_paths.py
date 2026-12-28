"""HAMCP-859: the path ha-mcp generates by default never leaves in any output.

ha-mcp serves its MCP endpoint below a secret path, and anyone who can reach
the app's port with that path can use the app's Home Assistant authority.
This server does not talk to ha-mcp since 2.21.0 and holds no address of it,
but the app can still be installed and can still print its path. So every
Engineering output is screened for the shape of the path ha-mcp generates
when none is set (``/private_`` and 22 token characters):

* URL percent-encoding of any character, with upper-, lower- or mixed-case
  hex digits, encoded any number of times (``%25`` repeated before the
  escape);
* JSON escapes: ``\\uXXXX`` (any case) and ``\\/``, nested to any depth (each
  serialization doubles the backslashes);
* a token cut at the end of a line or text or at a cut mark, behind a slash.

An ha-mcp address with a custom path is not hidden any more: up to 2.20 it
was, as the value of the ``upstream_dashboard_mcp_url`` option (HAMCP-288),
which 2.21.0 removed. A custom path, and a piece of a generated path without
its beginning, cannot be recognized, so a log source that prints the app's
own path is withheld (``is_withheld_addon_slug``).

Two groups of functions:

* the shape: ``generated_spans``, which the shared sanitizer adds to what it
  hides in new and outgoing text, ``redact_tree`` (a reply), ``redact_lines``
  and ``RedactingStream`` (the process log), ``contains_bytes`` and
  ``mask_bytes`` (every HTTP response);
* the configured value, of which there is none: ``spans``, ``contains``,
  ``redact``, ``fragments`` and ``generation`` find nothing. The verdict on a
  record that is stored already rests on these, so the shape never changes it.

The module has no Engineering imports, so every sanitizer, renderer and sink
can use it without an import cycle. It never logs, prints or returns a path.
"""

from __future__ import annotations

import io
import json
import re
import sys
import threading
from typing import Any, Callable

MARKER = "[REDACTED:token]"
# ha-mcp's generated paths start with this public prefix.
_PUBLIC_PREFIX = "private_"
_DECORATION_WINDOW = 16 * len("[truncated]")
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


def _hex(value: int) -> str:
    return "".join(
        f"[{digit.lower()}{digit.upper()}]" if digit.isalpha() else digit
        for digit in f"{value:02x}"
    )


def _char(char: str) -> str:
    """One ASCII character in every encoding this module recognizes: as it
    is, percent-encoded, and as a JSON escape behind one backslash or any
    number (each JSON serialization doubles it)."""

    code = _hex(ord(char))
    return f"(?:{re.escape(char)}|%(?:25)*{code}|" + r"\\+u00" + f"{code})"


def _entered(text: str) -> str:
    """``text`` in every encoding, its first character's backslash run entered
    only at the start of the run: a search costs one pass over a long run."""

    return _char(text[0]).replace(r"\\+", r"(?<!\\)\\+") + "".join(_char(char) for char in text[1:])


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
# in its longest recognized encoding, plus its decoration.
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
    """The generated paths of ``value`` with ``found`` masked: another secret
    right behind a token hides where the token ends."""

    masked = list(value)
    for start, stop in found:
        masked[start:stop] = "*" * (stop - start)
    return _shapes("".join(masked))


def _shape_spans(value: str) -> list[tuple[int, int]]:
    return [(start, stop) for _first, start, stop, _last in _shapes(value)]


def generated_spans(value: str, hidden: list[tuple[int, int]] = ()) -> list[tuple[int, int]]:
    """The generated ha-mcp paths of ``value``, also one whose token ends
    where a ``hidden`` part begins.

    For the finder of the shared sanitizer (HAMCP-859). It never decides
    about a record that is stored already.
    """

    if _PUBLIC_PREFIX not in value and "%" not in value and "\\" not in value:
        return []
    found = _shape_spans(value)
    if hidden:
        found.extend(shape[1:3] for shape in _ended_shapes(value, hidden))
    return found


def configured() -> bool:
    """Whether outgoing text has to be screened: always (HAMCP-859)."""

    return True


# The configured value (HAMCP-288). No option holds one since 2.21.0, so
# these find nothing and never change; callers outside this module remain.


def generation() -> int:
    return 0


def fragments() -> tuple[str, ...]:
    return ()


def spans(value: str, *, per_line: bool = False) -> list[tuple[int, int]]:
    return []


def contains(value: str) -> bool:
    return False


def redact(value: str) -> str:
    return value


def contains_bytes(value: bytes) -> bool:
    """True when ``mask_bytes`` would change ``value``."""

    return mask_bytes(value) != value


def _merge(found: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, stop in sorted(found):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def _outgoing(value: str) -> str:
    """``value`` as it may leave: every generated path replaced by the marker."""

    if type(value) is not str or not value:
        return value
    found = _merge(_shape_spans(value))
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


def redact_lines(value: str) -> str:
    """``value`` as the process log may show it; line breaks are kept."""

    return _outgoing(value)


def mask_bytes(value: bytes) -> bytes:
    """Same-length mask of every whole generated path, so framing stays valid."""

    if _PUBLIC_PREFIX.encode("ascii") not in value and b"%" not in value and b"\\" not in value:
        return value
    found = []
    for match in _SHAPE_DATA.finditer(value):
        token = _TOKEN_ESCAPE.sub(lambda item: chr(int(item[1], 16)), match[3].decode("ascii"))
        if _whole_token(token, match[1] is not None):
            found.append(match.span(2))
    if not found:
        return value
    output = bytearray(value)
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

    return _may_hold_shape(value)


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
    (``<repo>_ha_mcp``, ``ha_mcp_dev``).
    """

    if type(slug) is not str or not slug:
        return False
    normalized = slug.replace("-", "_")
    return _HA_MCP_SLUG.search(normalized) is not None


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
    held until its line ends, so a path written in pieces is still seen
    whole. A line longer than ``MAX_PENDING`` is written in bounded pieces:
    the last ``_SHAPE_WINDOW`` characters (enough for a generated path in its
    recognized encodings) stay held, and the split never falls inside such a
    path and its slash.
    """

    MAX_PENDING = 64 * 1024

    def __init__(self, target: Any) -> None:
        super().__init__()
        self._target = target
        self._pending = ""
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
                self._target.write(redact_lines(ready))
            while len(self._pending) > self.MAX_PENDING:
                self._emit_bounded()
        return len(text)

    def _emit_bounded(self) -> None:
        """Write the start of an over-long held line, keeping its tail held."""

        text = self._pending
        hold = min(_SHAPE_WINDOW, self.MAX_PENDING // 2)
        shapes = _shapes(text)
        split = _clear(len(text) - hold, [(first, stop) for first, _start, stop, _last in shapes])
        ready, self._pending = text[:split], text[split:]
        # Generated paths as the whole text shows them: the part alone does
        # not show what a token is followed by.
        found = _merge([(start, stop) for _first, start, stop, _last in shapes if stop <= split])
        self._target.write(_replace(ready, found))

    def flush(self) -> None:
        # A partial line stays held: it may be the start of a path.
        with self._lock:
            flush = getattr(self._target, "flush", None)
            if flush is not None:
                flush()

    def drain(self) -> None:
        with self._lock:
            ready, self._pending = self._pending, ""
            if ready:
                self._target.write(redact_lines(ready))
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
    rendered; this guard masks any whole generated path still present in a header
    value or body chunk of any response the wrapped application sends. It
    cannot see a path split across two body chunks (rendered responses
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
