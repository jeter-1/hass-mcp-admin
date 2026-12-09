"""Per-request correlation and safe telemetry context."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
import re
import threading
import time
from typing import Callable
import uuid

from .sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


@dataclass
class RequestTelemetry:
    request_id: str
    started: float = field(default_factory=time.perf_counter)
    tool_name: str | None = None
    tool_started: float | None = None
    tool_duration_ms: float | None = None
    ha_duration_ms: float = 0.0
    ha_request_count: int = 0
    ha_active_requests: int = 0
    ha_max_concurrent_requests: int = 0
    ha_span_started: float | None = None
    ha_span_finished: float | None = None
    upstream_duration_ms: float = 0.0
    upstream_request_count: int = 0
    upstream_active_requests: int = 0
    upstream_max_concurrent_requests: int = 0
    upstream_span_started: float | None = None
    upstream_span_finished: float | None = None
    retry_count: int = 0
    timeout_occurred: bool = False
    response_status: int | None = None
    endpoint_categories: set[str] = field(default_factory=set)
    error_code: str | None = None
    result_status: str | None = None
    completeness: str | None = None
    provider_dispatch_count: int = 0
    provider_success_count: int = 0
    provider_partial_count: int = 0
    provider_failure_count: int = 0
    caller_id: str = "anonymous"
    # HAMCP-602 (D8): a client-sent, screened label for the connection. It is
    # never authenticated and never feeds an authority, rate or approval
    # decision; audit records it next to ``session_label_authoritative: false``.
    session_label: str | None = None
    # HAMCP-191 H4: the inbound X-Request-ID failed the strict scan and was
    # replaced by an Engineering-generated ID. The rejected value is never kept.
    inbound_request_id_replaced: bool = False
    ordinary_fan_binding: str | None = field(default=None, repr=False)
    ordinary_power_binding: str | None = field(default=None, repr=False)
    ordinary_helper_value_binding: str | None = field(default=None, repr=False)
    ordinary_device_configuration_binding: str | None = field(default=None, repr=False)
    audit_context: dict[str, object] = field(default_factory=dict)
    # HAMCP-191 D4: this request's identity record of Engineering's own
    # marker-bearing output strings. Never shared between requests.
    sanitizer_registry: ReferenceMarkerRegistry = field(
        default_factory=ReferenceMarkerRegistry,
        repr=False,
        compare=False,
    )
    core_dispatch_authorizer: Callable[[], bool] | None = field(
        default=None,
        repr=False,
    )

    @property
    def total_duration_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 3)

    @property
    def ha_wall_clock_span_ms(self) -> float:
        if self.ha_span_started is None or self.ha_span_finished is None:
            return 0.0
        return round(max(0.0, self.ha_span_finished - self.ha_span_started) * 1000, 3)

    @property
    def upstream_wall_clock_span_ms(self) -> float:
        if self.upstream_span_started is None or self.upstream_span_finished is None:
            return 0.0
        return round(
            max(0.0, self.upstream_span_finished - self.upstream_span_started) * 1000,
            3,
        )

    def begin_ha_attempt(self, started: float) -> None:
        self.ha_request_count += 1
        self.ha_active_requests += 1
        self.ha_max_concurrent_requests = max(self.ha_max_concurrent_requests, self.ha_active_requests)
        self.ha_span_started = started if self.ha_span_started is None else min(self.ha_span_started, started)

    def finish_ha_attempt(self, finished: float) -> None:
        self.ha_active_requests = max(0, self.ha_active_requests - 1)
        self.ha_span_finished = finished if self.ha_span_finished is None else max(self.ha_span_finished, finished)

    def begin_upstream_attempt(self, started: float) -> None:
        self.upstream_request_count += 1
        self.upstream_active_requests += 1
        self.upstream_max_concurrent_requests = max(
            self.upstream_max_concurrent_requests, self.upstream_active_requests
        )
        self.upstream_span_started = (
            started
            if self.upstream_span_started is None
            else min(self.upstream_span_started, started)
        )

    def finish_upstream_attempt(self, finished: float, duration_ms: float) -> None:
        self.upstream_active_requests = max(0, self.upstream_active_requests - 1)
        self.upstream_duration_ms += max(0.0, duration_ms)
        self.upstream_span_finished = (
            finished
            if self.upstream_span_finished is None
            else max(self.upstream_span_finished, finished)
        )

    def record_provider_outcome(self, completeness: str) -> None:
        """Record one explicitly dispatched provider operation for this request."""

        self.provider_dispatch_count += 1
        if completeness == "complete":
            self.provider_success_count += 1
        elif completeness == "partial":
            self.provider_success_count += 1
            self.provider_partial_count += 1
        else:
            self.provider_failure_count += 1

    def authorize_core_dispatch(self) -> bool:
        """Commit request-bound Core authority at the provider boundary."""

        if self.core_dispatch_authorizer is None:
            return True
        try:
            return self.core_dispatch_authorizer() is True
        except Exception:
            return False


_REQUEST: ContextVar[RequestTelemetry | None] = ContextVar("engineering_request", default=None)


# HAMCP-191 H4: process count of inbound request IDs replaced because they
# failed the strict scan. A count only; no ID is ever recorded.
_REPLACEMENT_LOCK = threading.Lock()
_REQUEST_ID_REPLACEMENTS = 0


def normalize_request_id(candidate: str | None) -> str:
    if candidate and REQUEST_ID_PATTERN.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


def request_id_is_safe(candidate: str, known_secrets: tuple[str, ...] = ()) -> bool:
    """Whether a well-formed request ID passes the strict scan (HAMCP-191 H4).

    The request-ID alphabet admits token-shaped values (a JWT, a Matter
    payload, a ``name:value`` assignment or a configured secret). The ID is
    copied into execution tasks, plans, audit, logs and responses, so it is
    screened once, here, against every credential rule and the known secrets.
    """

    result = sanitize_untrusted_data(candidate, known_secrets=known_secrets)
    return not (result.failed_closed or result.redaction_applied)


SESSION_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def screened_session_label(
    candidate: str | None, known_secrets: tuple[str, ...] = ()
) -> str | None:
    """The client-sent session label when it is bounded and passes the strict scan.

    HAMCP-602 (D8): any client can claim any label, so the label is
    non-authoritative attribution only. A value outside the alphabet or the
    64-character bound, or one the credential rules or a known secret match,
    is dropped and never recorded.
    """

    if not candidate or not SESSION_LABEL_PATTERN.fullmatch(candidate):
        return None
    if not request_id_is_safe(candidate, tuple(secret for secret in known_secrets if secret)):
        return None
    return candidate


def request_id_replacement_count() -> int:
    """Inbound request IDs replaced since process start, for the health payload."""

    with _REPLACEMENT_LOCK:
        return _REQUEST_ID_REPLACEMENTS


def begin_request(
    candidate: str | None = None,
    *,
    known_secrets: tuple[str, ...] = (),
) -> tuple[RequestTelemetry, Token]:
    global _REQUEST_ID_REPLACEMENTS
    request_id = normalize_request_id(candidate)
    replaced = request_id == candidate and not request_id_is_safe(
        request_id, tuple(secret for secret in known_secrets if secret)
    )
    if replaced:
        request_id = uuid.uuid4().hex
        with _REPLACEMENT_LOCK:
            _REQUEST_ID_REPLACEMENTS += 1
    telemetry = RequestTelemetry(
        request_id=request_id, inbound_request_id_replaced=replaced
    )
    return telemetry, _REQUEST.set(telemetry)


def end_request(token: Token) -> None:
    _REQUEST.reset(token)


def current_telemetry() -> RequestTelemetry | None:
    return _REQUEST.get()


def current_request_id() -> str:
    telemetry = current_telemetry()
    return telemetry.request_id if telemetry else normalize_request_id(None)


def current_caller_id() -> str:
    telemetry = current_telemetry()
    return telemetry.caller_id if telemetry else "anonymous"


# HAMCP-181 PR2 (OD-6(ii)): the exact provider send boundary.  A mutation
# gateway calls ``mark_provider_send`` immediately before its client issues
# the one mutating request.  The F3 runtime observes the mark only while it
# awaits that gateway mutation; anywhere else the mark is a no-op.  The mark
# records a time only: it never sends, admits or authorizes anything.
_PROVIDER_SEND_OBSERVER: ContextVar[Callable[[], None] | None] = ContextVar(
    "provider_send_observer", default=None
)


def mark_provider_send() -> None:
    """Report that the mutating request is being issued now."""

    observer = _PROVIDER_SEND_OBSERVER.get()
    if observer is not None:
        observer()


@contextmanager
def observe_provider_send(observer: Callable[[], None]) -> Iterator[None]:
    """Route ``mark_provider_send`` to ``observer`` within this context."""

    token = _PROVIDER_SEND_OBSERVER.set(observer)
    try:
        yield
    finally:
        _PROVIDER_SEND_OBSERVER.reset(token)


# HAMCP-644 (D27): the provider frame-written boundary.  ``mark_provider_send``
# fires before the client connects, so it cannot prove the command frame left
# the process.  The websocket client calls ``mark_provider_frame_written`` once,
# immediately after the command frame is written; only then is a send time a
# proof that the one call was issued.  A no-op unless a runtime observes it.
_PROVIDER_FRAME_OBSERVER: ContextVar[Callable[[], None] | None] = ContextVar(
    "provider_frame_observer", default=None
)


def mark_provider_frame_written() -> None:
    """Report that the command frame has just been written."""

    observer = _PROVIDER_FRAME_OBSERVER.get()
    if observer is not None:
        observer()


@contextmanager
def observe_provider_frame(observer: Callable[[], None]) -> Iterator[None]:
    """Route ``mark_provider_frame_written`` to ``observer`` in this context."""

    token = _PROVIDER_FRAME_OBSERVER.set(observer)
    try:
        yield
    finally:
        _PROVIDER_FRAME_OBSERVER.reset(token)
