"""Observable Home Assistant REST transport with safe error mapping."""

import asyncio
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import json
import re
import time
from typing import Any, Iterator

import aiohttp

from ..configuration import Settings
from ..errors import (
    AutomationNotFoundError,
    EntityNotFoundError,
    ErrorCode,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..observability import METRICS
from ..request_context import current_telemetry
from .. import secret_set
from ..sanitization import (
    MARKER_COLLISION, REDACTION_MARKER, SANITIZATION_FAILURE_MARKER, WRAPPED_SECRET_FLOOR,
    ScreenedSpans, sanitize_untrusted_data,
)
from .paths import Route, request_url, require_route
from .single_read import SINGLE_READ, session_options, response_text
from . import logbook


@dataclass(frozen=True)
class ExpectedHttpStatus:
    """Internal marker for an explicitly expected upstream branch."""

    status: int


def endpoint_category(path: str) -> str:
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return "root"
    if segments[0] == "config" and len(segments) > 1:
        return f"config/{segments[1]}"
    return segments[0]


# HAMCP-614 (E063, P5): the reason Core gave for rejecting a request. Core's
# 400 body for a template render and for an automation or script configuration
# POST says why ("Error rendering template: ...", "Message malformed: ..."),
# and from 2026.12.0 the configuration POST adds an ``errors`` array of
# ``{message, path, code, ...}`` entries. The body was read and dropped, so the
# caller saw only "HTTP 400". Only these routes and this status are read; the
# reason is a closed, bounded, sanitized copy and never the raw body.
PROVIDER_REASON_STATUS = 400
PROVIDER_REASON_MAX_BODY_CHARS = 16_384
PROVIDER_REASON_MAX_TEXT_CHARS = 256
PROVIDER_REASON_MAX_ERRORS = 5
PROVIDER_REASON_MAX_PATH_SEGMENTS = 8
PROVIDER_REASON_MAX_SEGMENT_CHARS = 64
PROVIDER_REASON_MAX_CODE_CHARS = 64
PROVIDER_REASON_UNAVAILABLE = {"reason_detail": "unavailable"}
_REASON_CODE = re.compile(r"[A-Za-z0-9_.:-]+")
_REASON_INT_LIMIT = 2**63
# A cut is marked with plain dots, not TRUNCATION_SUFFIX: that suffix reads as an
# Engineering marker, so the plan-content screen would rewrite a stored receipt
# that carried it and the bounded reason would be lost.
_REASON_CUT = "..."
# HAMCP-728: a known secret this long without whitespace is also matched with
# whitespace inserted (the access secret is 24+ characters, the Core token far
# longer); a shorter one would match ordinary words. A piece this long of a
# secret present in the text does not survive the screen, unless the text also
# holds it apart from the secret.
_WRAPPED_SECRET_FLOOR = WRAPPED_SECRET_FLOOR
# R746 load: the whitespace-varied search for a present secret costs about the
# reason's length times the secret's at worst (a secret repeating within itself,
# matched with whitespace between its characters, through a long run of that
# repetition). A collapsed reason longer than this that holds a known secret is
# withheld whole without that search. It equals the REST body cap, so every
# REST reason is searched; only a longer template or condition reply holding a
# secret is withheld unsearched.
_SECRET_SCAN_MAX_CHARS = PROVIDER_REASON_MAX_BODY_CHARS
_SECRET_MARKER = "[REDACTED:token]"


def provider_reason_route(method: str, route: Any, status: int) -> bool:
    """Whether Core's reply for this request carries a reason worth keeping."""
    if status != PROVIDER_REASON_STATUS or method != "POST":
        return False
    return (route.template == "/template"
            or route.template == "/config/automation/config/{}"
            or route.template == "/config/script/config/{}")


def _reason_code(value: Any, known_secrets: tuple[str, ...]) -> str | None:
    """``value`` when it is a short closed-grammar code that survives the sanitizer unchanged."""
    if (type(value) is not str or len(value) > PROVIDER_REASON_MAX_CODE_CHARS
            or not _REASON_CODE.fullmatch(value)):
        return None
    safe = sanitize_untrusted_data(value, known_secrets=known_secrets).value
    if (type(safe) is not str or len(safe) > PROVIDER_REASON_MAX_CODE_CHARS
            or not _REASON_CODE.fullmatch(safe)):
        return None
    return safe


def _reason_cut(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, never inside a redaction marker (HAMCP-727).

    A marker that would cross the cut is dropped whole. When the cut would
    drop every marker, the whole text is withheld (R746-05), so a cut never
    hides that the text was redacted and nothing is placed past the cut.
    """
    if len(text) <= limit:
        return text
    end = limit - len(_REASON_CUT)
    markers = list(REDACTION_MARKER.finditer(text))
    for marker in markers:
        if marker.start() >= end:
            break
        if end < marker.end():
            end = marker.start()
            break
    kept = text[:end]
    if markers and REDACTION_MARKER.search(kept) is None:
        return _SECRET_MARKER
    return kept + _REASON_CUT


def _present_secrets(value: str, known_secrets: tuple[str, ...]) -> tuple[str, ...]:
    """The whitespace-free form of each known secret found in ``value`` with any whitespace."""
    squashed = "".join(value.split())
    return tuple(dict.fromkeys(
        compact for compact in ("".join(secret.split()) for secret in known_secrets)
        if compact and compact in squashed))


def _occurrence_pattern(secret: str) -> "re.Pattern[str]":
    """Every occurrence of ``secret``, overlapping ones included, as group 1.

    A secret of at least ``_WRAPPED_SECRET_FLOOR`` characters without
    whitespace is matched with any whitespace between its characters
    (``\\s*`` sits between literal characters, none of them whitespace, so a
    failed attempt backtracks only within the whitespace runs it crossed); a
    shorter one only as written with its whitespace collapsed.
    """
    compact = "".join(secret.split())
    body = (r"\s*".join(map(re.escape, compact)) if len(compact) >= _WRAPPED_SECRET_FLOOR
            else re.escape(" ".join(secret.split())))
    return re.compile(f"(?=({body}))")


def _occurrences(text: str, secret: str) -> Iterator[tuple[int, int]]:
    """The span of every occurrence of ``secret`` in ``text`` (``_occurrence_pattern``), found lazily."""
    return (match.span(1) for match in _occurrence_pattern(secret).finditer(text))


def _exact_spans(text: str, secret: str) -> list[tuple[int, int]]:
    """The span of each occurrence of ``secret`` as written, up to the first that overlaps another.

    Two occurrences of one secret that overlap are the same length, so each
    takes only part of the other, and that pair alone withholds the text
    (R746-02). The search stops there: a secret that repeats within itself,
    repeated through a long reason, would otherwise give a span at nearly
    every repetition.
    """
    spans: list[tuple[int, int]] = []
    index = text.find(secret)
    while index >= 0:
        spans.append((index, index + len(secret)))
        if len(spans) > 1 and index < spans[-2][1]:
            break
        index = text.find(secret, index + 1)
    return spans


def _screen_splits_a_secret(text: str, safe: str, known_secrets: tuple[str, ...],
                            present: tuple[str, ...], spans: ScreenedSpans) -> bool:
    """Whether the screen of ``text`` may have replaced only part of an occurrence of a secret.

    R746-02. The screen replaces each known secret as written, so every such
    occurrence in ``text`` becomes a marker. Every occurrence of a present
    secret, exact or with whitespace, must either lie inside one of those
    occurrences (its own included) or touch none of them; otherwise the
    marker for the other occurrence may leave the rest of it visible, whatever
    the order of the secrets. An occurrence inside none must reach
    ``safe`` whole, so no rule's marker took part of it either: the screen
    only replaces text with markers, so each occurrence in ``safe`` is one of
    those left whole, and fewer of them means a marker took part of one.
    Coverage is decided per occurrence; when it cannot be established, the
    text is withheld.

    HAMCP-761: the screen now finds a wrapped secret itself. An occurrence it
    took is covered only if it lies whole inside one span the screen replaced
    and no span of the rules run in turn (``spans.hidden``) took a part of
    it; one that only stands beside it does not count. Any other occurrence
    must still reach ``safe`` whole.
    """
    exact = sorted({span for secret in known_secrets for span in _exact_spans(text, secret)})
    lows = [low for low, _high in exact]
    widest = max((high - low for low, high in exact), default=0)
    replaced, hidden = spans.replaced, spans.hidden
    hidden_ends = [high for _low, high in hidden]
    for secret in dict.fromkeys(known_secrets):
        if "".join(secret.split()) not in present:
            continue
        free = 0
        for start, stop in _occurrences(text, secret):
            inside = False
            # Only a span that starts within ``widest`` of ``start`` can reach it.
            for index in range(bisect_left(lows, start - widest), len(exact)):
                low, high = exact[index]
                if low >= stop:
                    break
                if high <= start:
                    continue
                if low <= start and stop <= high:
                    inside = True
                    continue
                return True
            if inside:
                continue
            index = bisect_right(replaced, (start, len(text) + 1)) - 1
            if index >= 0 and stop <= replaced[index][1]:
                index = bisect_left(hidden_ends, start + 1)
                if index == len(hidden) or hidden[index][0] >= stop:
                    continue
            free += 1
        if free and sum(1 for _span in _occurrences(safe, secret)) < free:
            return True
    return False


def _redact_wrapped(text: str, known_secrets: tuple[str, ...]) -> str:
    """``text`` with every whitespace-varied occurrence of a known secret replaced by a marker.

    Every occurrence of every secret, overlapping ones included, is found in
    the same text before any is replaced, and overlapping ones (and any
    marker they touch) are merged, so the result does not depend on the
    order of the secrets.
    """
    present = set(_present_secrets(text, known_secrets))
    spans: list[tuple[int, int]] = []
    for secret in dict.fromkeys(known_secrets):
        if "".join(secret.split()) in present:
            spans.extend(_occurrences(text, secret))
    if not spans:
        return text
    spans.extend(marker.span() for marker in REDACTION_MARKER.finditer(text))
    spans.sort()
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    output: list[str] = []
    position = 0
    for start, end in merged:
        output.append(text[position:start])
        piece = text[start:end]
        output.append(piece if REDACTION_MARKER.fullmatch(piece) else _SECRET_MARKER)
        position = end
    output.append(text[position:])
    return "".join(output)


def _reason_text(value: Any, limit: int, known_secrets: tuple[str, ...]) -> str | None:
    """``value`` as one sanitized line of at most ``limit`` characters, or ``None``.

    HAMCP-728: the whitespace is collapsed for the reply, so a known secret
    that holds whitespace, or that Core's text wrapped, no longer matches as
    written. The collapsed text is screened first exactly as before, so every
    rule still sees its whole context. If that screen may have replaced only
    part of an occurrence of a present secret (``_screen_splits_a_secret``),
    the whole text is withheld; so is a text longer than
    ``_SECRET_SCAN_MAX_CHARS`` that holds a present secret, without that
    search and without the screen, which searches the same way (R746 load). Otherwise each whitespace-varied occurrence of
    a known secret is replaced by a marker. The cut follows and never ends
    inside a marker (HAMCP-727, R746-05). A reply that still holds a known
    secret as written (a marker's own words, such as an endpoint query key
    ``token``) is withheld whole too, as the first marker that holds none,
    so a later screen for that secret cannot break a marker; ``None`` if
    every marker holds one.

    HAMCP-726: the process-wide known-secret set joins ``known_secrets``. The
    whitespace-varied search skips the set's public endpoint entries (the
    host), which are still screened as written.
    """
    if type(value) is not str:
        return None
    text = " ".join(value.split())
    if not text:
        return None
    known_secrets = secret_set.union(known_secrets)
    wrapped = secret_set.private(known_secrets)
    present = _present_secrets(value, wrapped)
    if present and len(text) > _SECRET_SCAN_MAX_CHARS:
        reply = _SECRET_MARKER
    else:
        spans = ScreenedSpans()
        safe = sanitize_untrusted_data(text, known_secrets=known_secrets, spans=spans).value
        if type(safe) is not str:
            reply = SANITIZATION_FAILURE_MARKER
        elif present and _screen_splits_a_secret(text, safe, known_secrets, present, spans):
            reply = _SECRET_MARKER
        else:
            reply = _reason_cut(_redact_wrapped(safe, wrapped) if present else safe, limit)
    if any(secret in reply for secret in known_secrets):
        return next((marker for marker in (_SECRET_MARKER, MARKER_COLLISION)
                     if not any(secret in marker for secret in known_secrets)), None)
    return reply


def _reason_path(value: Any, known_secrets: tuple[str, ...]) -> list[str | int] | None:
    if type(value) is not list:
        return None
    path: list[str | int] = []
    for segment in value[:PROVIDER_REASON_MAX_PATH_SEGMENTS]:
        if type(segment) is int and -_REASON_INT_LIMIT <= segment < _REASON_INT_LIMIT:
            path.append(segment)
            continue
        text = _reason_text(segment, PROVIDER_REASON_MAX_SEGMENT_CHARS, known_secrets)
        path.append(text if text is not None else "?")
    if len(value) > PROVIDER_REASON_MAX_PATH_SEGMENTS:
        path.append("...")
    return path


def bounded_provider_reason(body: Any, known_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    """A closed, bounded, sanitized reason from Core's 400 body.

    Fields: ``message``; ``errors`` (at most five of ``message``, ``path``,
    ``code``) and ``errors_omitted`` when entries were skipped or cut. Core's
    ``translation_*`` and ``translation_placeholders`` are never carried. A
    body that is not a JSON object with a text ``message`` gives
    ``{"reason_detail": "unavailable"}``. Core 2026.11.3 sends ``message``
    only; 2026.12.0 adds ``errors`` to the automation and script routes.
    """
    secrets = tuple(secret for secret in known_secrets if isinstance(secret, str) and secret)
    if type(body) is not str or len(body) > PROVIDER_REASON_MAX_BODY_CHARS:
        return dict(PROVIDER_REASON_UNAVAILABLE)
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        return dict(PROVIDER_REASON_UNAVAILABLE)
    if type(parsed) is not dict:
        return dict(PROVIDER_REASON_UNAVAILABLE)
    message = _reason_text(parsed.get("message"), PROVIDER_REASON_MAX_TEXT_CHARS, secrets)
    if message is None:
        return dict(PROVIDER_REASON_UNAVAILABLE)
    reason: dict[str, Any] = {"message": message}
    entries = parsed.get("errors")
    if type(entries) is list and entries:
        kept: list[dict[str, Any]] = []
        for entry in entries[:PROVIDER_REASON_MAX_ERRORS]:
            text = (
                _reason_text(entry.get("message"), PROVIDER_REASON_MAX_TEXT_CHARS, secrets)
                if type(entry) is dict else None
            )
            if text is None:
                continue
            item: dict[str, Any] = {"message": text}
            path = _reason_path(entry.get("path"), secrets)
            if path is not None:
                item["path"] = path
            code = _reason_code(entry.get("code"), secrets)
            if code is not None:
                item["code"] = code
            kept.append(item)
        if kept:
            reason["errors"] = kept
        omitted = len(entries) - len(kept)
        if omitted:
            reason["errors_omitted"] = omitted
    return reason


def carried_provider_reason(details: Any) -> dict[str, Any]:
    """``{"provider_reason": ...}`` rebuilt from a rejection's details, else ``{}``.

    A write path that turns Core's 400 into its own rejection adopts the reason
    through this: the value is rebuilt from the closed fields, so nothing else
    on the source details crosses over.
    """
    reason = details.get("provider_reason") if isinstance(details, dict) else None
    if type(reason) is not dict:
        return {}
    if reason == PROVIDER_REASON_UNAVAILABLE:
        return {"provider_reason": dict(PROVIDER_REASON_UNAVAILABLE)}
    message = reason.get("message")
    if type(message) is not str or len(message) > PROVIDER_REASON_MAX_TEXT_CHARS:
        return {}
    carried: dict[str, Any] = {"message": message}
    entries = reason.get("errors")
    if type(entries) is list:
        items = []
        for entry in entries[:PROVIDER_REASON_MAX_ERRORS]:
            if type(entry) is not dict or type(entry.get("message")) is not str:
                continue
            if len(entry["message"]) > PROVIDER_REASON_MAX_TEXT_CHARS:
                continue
            item = {"message": entry["message"]}
            path = entry.get("path")
            if type(path) is list and len(path) <= PROVIDER_REASON_MAX_PATH_SEGMENTS + 1 and all(
                    (type(s) is int or (type(s) is str and len(s) <= PROVIDER_REASON_MAX_SEGMENT_CHARS))
                    for s in path):
                item["path"] = list(path)
            code = _reason_code(entry.get("code"), ())
            if code is not None:
                item["code"] = code
            items.append(item)
        if items:
            carried["errors"] = items
    omitted = reason.get("errors_omitted")
    if type(omitted) is int and omitted > 0:
        carried["errors_omitted"] = omitted
    return {"provider_reason": carried}


class HomeAssistantRestClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _record(self, started: float, category: str, *, timeout: bool = False) -> float:
        finished = time.perf_counter()
        duration = round((finished - started) * 1000, 3)
        METRICS.record_ha(duration, timeout=timeout)
        telemetry = current_telemetry()
        if telemetry:
            telemetry.ha_duration_ms += duration
            telemetry.finish_ha_attempt(finished)
            telemetry.timeout_occurred = telemetry.timeout_occurred or timeout
            telemetry.endpoint_categories.add(category)
        return duration

    async def request(
        self,
        method: str,
        path: Route,
        body: Any = None,
        raw: bool = False,
        expected_statuses: frozenset[int] = frozenset(),
        *,
        logbook_read: bool = False,
    ) -> Any:
        # HAMCP-200: the route is verified before a credential, telemetry
        # authorization or session exists. An unsafe path fails closed here.
        route = require_route(path, method)
        url = request_url(self.settings.api_url, route, method)
        if logbook_read and (method != "GET" or route.template != "/logbook/{}"
                             or body is not None or not raw or expected_statuses):
            raise ValueError("invalid_internal_logbook_request")
        headers = {
            "Authorization": f"Bearer {self.settings.ha_token}",
            "Content-Type": "application/json",
        }
        category = endpoint_category(route.template)
        telemetry = current_telemetry()
        if telemetry is not None and not telemetry.authorize_core_dispatch():
            telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
            raise HomeAssistantUnavailableError(
                details={
                    "method": method,
                    "endpoint_category": category,
                }
            )
        started = time.perf_counter()
        if telemetry:
            telemetry.begin_ha_attempt(started)
        timeout = (aiohttp.ClientTimeout(
            total=min(self.settings.ha_timeout_seconds, logbook.MAX_SECONDS),
            ceil_threshold=float("inf"),
        ) if logbook_read else aiohttp.ClientTimeout(total=self.settings.ha_timeout_seconds))
        recorded = False

        def record(*, timeout=False):
            nonlocal recorded
            if not recorded:
                recorded = True
                self._record(started, category, timeout=timeout)

        try:
            options = ({"middlewares": (logbook.no_retry,), "auto_decompress": False,
                        "headers": {"Accept-Encoding": "identity"}}
                       if logbook_read else session_options())
            async with aiohttp.ClientSession(timeout=timeout, **options) as session:
                async with session.request(
                    method, url, headers=headers, json=body, allow_redirects=False
                ) as response:
                    # Received HTTP failure is authoritative even if its body
                    # is oversized, encoded or malformed. Do not consume it.
                    text = ("" if logbook_read and response.status >= 300 else
                            await logbook.read_body(response) if logbook_read else
                            await response_text(response))
                    record()
                    if response.status in expected_statuses:
                        return ExpectedHttpStatus(response.status)
                    if response.status >= 300:
                        # Redirects are never followed; a 3xx is a failure.
                        details = {
                            "status": response.status,
                            "method": method,
                            "endpoint_category": category,
                            "provider_response_received": True,
                        }
                        if provider_reason_route(method, route, response.status):
                            details["provider_reason"] = bounded_provider_reason(
                                text,
                                (self.settings.ha_token, getattr(self.settings, "access_secret", "")),
                            )
                        if response.status == 404 and route.template == "/states/{}":
                            error = EntityNotFoundError(details=details)
                        elif response.status == 404 and "/automation/" in route.template:
                            error = AutomationNotFoundError(details=details)
                        else:
                            error = HomeAssistantApiError(details=details)
                        telemetry = current_telemetry()
                        if telemetry:
                            telemetry.error_code = error.code.value
                        raise error
                    if raw:
                        return text
                    try:
                        return json.loads(text) if text else None
                    except json.JSONDecodeError:
                        return text
        except (asyncio.TimeoutError, TimeoutError) as exc:
            record(timeout=True)
            raise HomeAssistantTimeoutError(
                details={"method": method, "endpoint_category": category}
            ) from exc
        except (aiohttp.ClientConnectionError, OSError) as exc:
            record()
            raise HomeAssistantUnavailableError(
                details={"method": method, "endpoint_category": category}
            ) from exc
        except aiohttp.ClientPayloadError:
            if not logbook_read:
                raise
            raise logbook.invalid_response() from None
        finally:
            # Scoped transport refusals/cancellation may exit before a response.
            # Complete attempt timing once without altering normal call behavior.
            if SINGLE_READ.get() or logbook_read:
                record()
