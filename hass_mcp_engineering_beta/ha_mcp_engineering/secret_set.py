"""HAMCP-726: one process-wide known-secret set for every screen.

Each screen used to see only the secrets its caller passed: most passed the
access secret and the Core token, some the access secret alone (the audit
sink, structured log events, the dependency analysis), and a few the whole
upstream endpoint list. Startup now configures one set, the access secret,
the Core token and the endpoint's credential parts (the fragments
``secret_paths`` matches, never a query key name), and every primitive that
compares text with known secrets reads it through ``union``. A screen added
later sees the set without a call-site change.

Only a value of at least ``MIN_LENGTH`` characters joins the set: a shorter
one would match ordinary words in every screen. A caller that passes a
shorter secret of its own still screens it as before.

``public`` holds the endpoint entries that carry no credential (the host, and
a path or netloc without one). They are not in the set; a screen that also
matches a whitespace-varied form of each secret skips them there, so a host
name split by a line wrap stays readable.

``redact_tree`` is the response backstop: every string and key of a response
with each set value replaced, so a path without a screen can never return
one.

The module has no Engineering imports, so every sanitizer and renderer can
use it without an import cycle. It never logs, prints or returns a value
except to the screens that match it.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import threading
from typing import Any, Iterable

MIN_LENGTH = 8
# The credential key words (governance's ``SENSITIVE_KEYS``). A value equal to
# one, casefolded, is a dictionary word: it never joins the set or the full
# endpoint list, or it would be replaced before the rule reading ``password=``.
KEY_WORDS = frozenset({
    "access_secret",
    "authorization",
    "cookie",
    "password",
    "token",
    "api_key",
    "webhook_id",
})
MARKER = "[REDACTED:token]"
# A value can never sit inside this one (it is shorter than ``MIN_LENGTH``).
_SHORT_MARKER = "***"


@dataclass(frozen=True)
class _State:
    values: tuple[str, ...] = ()
    public: tuple[str, ...] = ()
    pattern: "re.Pattern[str] | None" = None
    rendered: "re.Pattern[str] | None" = None
    marker: str = MARKER
    generation: int = 0


_LOCK = threading.Lock()
_STATE = _State()


def configure(values: Iterable[str], *, public: Iterable[str] = ()) -> None:
    """Install the set; ``values`` shorter than ``MIN_LENGTH`` are left out."""

    global _STATE
    kept = tuple(dict.fromkeys(
        value for value in values if isinstance(value, str) and len(value) >= MIN_LENGTH
    ))
    shown = tuple(dict.fromkeys(
        item for item in public if isinstance(item, str) and item and item not in kept
    ))
    pattern = _alternation(kept)
    # Each value as written and as JSON renders it inside a string.
    rendered = _alternation(dict.fromkeys(
        form for value in kept for form in (value, json.dumps(value)[1:-1])
    ))
    marker = next(item for item in (MARKER, _SHORT_MARKER)
                  if not any(value in item for value in kept))
    with _LOCK:
        _STATE = _State(kept, shown, pattern, rendered, marker, _STATE.generation + 1)


def _alternation(items: Iterable[str]) -> "re.Pattern[str] | None":
    # Longest first, so a value wins over a shorter one it contains.
    ordered = sorted(items, key=lambda item: (-len(item), item))
    return re.compile("|".join(re.escape(item) for item in ordered)) if ordered else None


def reset() -> None:
    """Remove the set (tests only)."""

    configure(())


def generation() -> int:
    return _STATE.generation


def configured() -> bool:
    return _STATE.pattern is not None


def marker() -> str:
    """The marker ``configure`` chose: one no value of the set sits inside."""

    return _STATE.marker


def values() -> tuple[str, ...]:
    return _STATE.values


def public() -> tuple[str, ...]:
    return _STATE.public


def union(known: tuple[str, ...]) -> tuple[str, ...]:
    """``known``, then each set value it does not already hold."""

    extra = tuple(value for value in _STATE.values if value not in known)
    return tuple(known) + extra if extra else tuple(known)


def private(known: tuple[str, ...]) -> tuple[str, ...]:
    """``known`` without the public endpoint entries."""

    shown = _STATE.public
    return tuple(secret for secret in known if secret not in shown) if shown else tuple(known)


def contains(value: str) -> bool:
    pattern = _STATE.pattern
    return pattern is not None and pattern.search(value) is not None


def rendered_in(output: str) -> bool:
    """Whether serialized JSON ``output`` holds a value, as written or escaped."""

    rendered = _STATE.rendered
    return rendered is not None and rendered.search(output) is not None


def redact(value: str) -> str:
    """``value`` with every set value replaced by the marker."""

    state = _STATE
    if state.pattern is None:
        return value
    return state.pattern.sub(state.marker, value)


def redact_tree(value: Any) -> Any:
    """``value`` with every string and mapping key redacted; other values kept."""

    if _STATE.pattern is None:
        return value
    return _redact_tree(value, 0)


def _redact_tree(value: Any, depth: int) -> Any:
    if isinstance(value, str):
        # A str subclass renders as its text; it is replaced only if changed.
        text = str.__getitem__(value, slice(None))
        safe = redact(text)
        return value if safe == text else safe
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth > 200:
        return _STATE.marker
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            safe_key = redact(key) if type(key) is str else key
            if safe_key in redacted:
                # Two keys now read alike: keeping one would drop the other's
                # entry unseen, so the whole mapping is withheld instead.
                return _STATE.marker
            redacted[safe_key] = _redact_tree(item, depth + 1)
        return redacted
    if isinstance(value, list):
        return [_redact_tree(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_tree(item, depth + 1) for item in value)
    # Rendered with ``default=str``: the text it would render, redacted.
    text = str(value)
    safe = redact(text)
    return value if safe == text else safe
