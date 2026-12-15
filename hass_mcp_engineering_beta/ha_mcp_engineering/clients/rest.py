"""Observable Home Assistant REST transport with safe error mapping."""

import asyncio
from dataclasses import dataclass
import json
import re
import time
from typing import Any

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
from ..sanitization import REDACTION_MARKER, SANITIZATION_FAILURE_MARKER, sanitize_untrusted_data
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
# longer); a shorter one would match ordinary words.
_WRAPPED_SECRET_FLOOR = 8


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


def _wrapped_secret_pattern(compact: str) -> "re.Pattern[str]":
    """A whitespace-free secret, matched with any whitespace between its characters.

    ``\\s*`` sits between literal characters, none of them whitespace, so a
    failed attempt backtracks only within the whitespace runs it crossed.
    """
    return re.compile(r"\s*".join(map(re.escape, compact)))


def _reason_cut(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, never inside a redaction marker (HAMCP-727)."""
    if len(text) <= limit:
        return text
    end = limit - len(_REASON_CUT)
    for marker in REDACTION_MARKER.finditer(text):
        if marker.start() >= end:
            break
        if end < marker.end():
            end = marker.start()
            break
    return text[:end] + _REASON_CUT


def _reason_text(value: Any, limit: int, known_secrets: tuple[str, ...]) -> str | None:
    """``value`` as one sanitized line of at most ``limit`` characters, or ``None``.

    HAMCP-728: the whitespace is collapsed for the reply, and a known secret
    that holds whitespace, or that Core's text wrapped, would no longer match
    after it. Before the collapse, each known secret of at least
    ``_WRAPPED_SECRET_FLOOR`` characters without whitespace that appears with
    any whitespace between its characters is rewritten to its own collapsed
    form; the screen then knows each secret as written and collapsed. A
    shorter secret is matched only as written or collapsed. The cut follows
    the screen and drops a marker that would cross it whole (HAMCP-727).
    """
    if type(value) is not str:
        return None
    squashed = "".join(value.split())
    for secret in known_secrets:
        compact = "".join(secret.split())
        if len(compact) < _WRAPPED_SECRET_FLOOR or compact not in squashed:
            continue
        collapsed = " ".join(secret.split())
        value = _wrapped_secret_pattern(compact).sub(lambda _match: collapsed, value)
    text = " ".join(value.split())
    if not text:
        return None
    screen = tuple(dict.fromkeys(
        (*known_secrets, *(form for form in (" ".join(secret.split()) for secret in known_secrets) if form))))
    result = sanitize_untrusted_data(text, known_secrets=screen)
    safe = result.value
    if type(safe) is not str:
        return SANITIZATION_FAILURE_MARKER
    return _reason_cut(safe, limit)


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
