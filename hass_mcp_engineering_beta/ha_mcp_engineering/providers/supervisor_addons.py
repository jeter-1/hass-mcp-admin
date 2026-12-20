"""Native Supervisor add-on client (HAMCP-809, release 2.19.0 A2).

Engineering reads installed add-ons and sends add-on lifecycle actions to
Supervisor itself, with the add-on's own Supervisor token. Every request
names one entry of the closed ``ROUTES`` table; a slug enters a template only
after validation, and only ``rest_path``/``request_url`` (HAMCP-200) build
the URL. There is no free-form path, no retry, no redirect and no fallback
route: a 404 or 405 from a missing route is ``capability_unavailable``.

Responses pass a positive field allowlist at the parse boundary. Every other
key, add-on ``options`` included, is dropped there and only its NAME is
reported (``fields_withheld``, at most 32 names, then an overflow count).

A lifecycle POST is sent at most once. The transport's own refusals run
first (``precheck``); then ``before_dispatch`` and ``mark_provider_send`` run
immediately before the send. Any failure after that boundary without a
response is ``indeterminate_dispatch``: the caller reads the add-on back and
never resends. The Engineering add-on itself is reachable only through
``POST /addons/self/restart``; start, stop and update of the Engineering
add-on, and the literal ``self`` slug on any slug route, are refused before
any request exists.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
import inspect
import json
import math
import re
import time
from typing import Any

import aiohttp

from ..clients.paths import UnsafeRequestPathError, request_url, rest_path
from ..observability import METRICS
from ..request_context import current_telemetry, mark_provider_send
from .supervisor_self import strict_json_loads


SUPERVISOR_BASE_URL = "http://supervisor"
PROVIDER_ID = "direct_supervisor_addon_lifecycle"
PROVIDER_CONTRACT_MODEL = "direct-supervisor-addon-v1"
TRANSPORT = "supervisor_rest"


@dataclass(frozen=True)
class RouteSpec:
    method: str
    template: str
    slug_bound: bool
    max_bytes: int


# The closed route table (A2 note §(c)). Nothing else is ever requested.
# Each route is built only from its own registered literal (HAMCP-200,
# D103b); ``rest_path`` is looked up when a route is built.
_ROUTE_BUILDERS: Mapping[str, Callable[..., Any]] = {
    "list": lambda: rest_path("/addons"),
    "info": lambda slug: rest_path("/addons/{}/info", slug),
    "stats": lambda slug: rest_path("/addons/{}/stats", slug),
    "self_info": lambda: rest_path("/addons/self/info"),
    "supervisor_info": lambda: rest_path("/supervisor/info"),
    "start": lambda slug: rest_path("/addons/{}/start", slug),
    "stop": lambda slug: rest_path("/addons/{}/stop", slug),
    "restart": lambda slug: rest_path("/addons/{}/restart", slug),
    "update": lambda slug: rest_path("/store/addons/{}/update", slug),
    "self_restart": lambda: rest_path("/addons/self/restart"),
    "options": lambda slug: rest_path("/addons/{}/options", slug),
    "options_validate": lambda slug: rest_path("/addons/{}/options/validate", slug),
}
_ROUTE_SHAPES: Mapping[str, tuple[str, bool, int]] = {
    "list": ("GET", False, 1024 * 1024),
    "info": ("GET", True, 512 * 1024),
    "stats": ("GET", True, 64 * 1024),
    "self_info": ("GET", False, 512 * 1024),
    "supervisor_info": ("GET", False, 256 * 1024),
    "start": ("POST", True, 64 * 1024),
    "stop": ("POST", True, 64 * 1024),
    "restart": ("POST", True, 64 * 1024),
    "update": ("POST", True, 64 * 1024),
    "self_restart": ("POST", False, 64 * 1024),
    "options": ("POST", True, 64 * 1024),
    "options_validate": ("POST", True, 64 * 1024),
}
ROUTES: Mapping[str, RouteSpec] = {
    key: RouteSpec(
        method,
        _ROUTE_BUILDERS[key](*(("route_template",) if slug_bound else ())).template,
        slug_bound,
        max_bytes,
    )
    for key, (method, slug_bound, max_bytes) in _ROUTE_SHAPES.items()
}
SLUG_ACTIONS = frozenset({"start", "stop", "restart", "update"})
# Engineering takes its own backup as a separate step (A2 e3); the update is
# awaited in the foreground and bounded by UPDATE_TIMEOUT_SECONDS (e5).
UPDATE_BODY: Mapping[str, bool] = {"backup": False, "background": False}

READ_TIMEOUT_BOUNDS = (1.0, 30.0)
ACTION_TIMEOUT_SECONDS = 30.0
UPDATE_TIMEOUT_SECONDS = 600.0
MAX_ADDONS = 1000
STATS_STARTED_CAP = 32
STATS_CONCURRENCY = 4
STATS_CALL_BUDGET_SECONDS = 45.0
MAX_WITHHELD_NAMES = 32
# A2 options (O4b): the info read, the one options POST and the planning
# validate call each have their own bound.
OPTIONS_INFO_TIMEOUT_SECONDS = 15.0
OPTIONS_TIMEOUT_SECONDS = 30.0
VALIDATE_TIMEOUT_SECONDS = 60.0
# Only these roles read options in full; under any other role Supervisor
# returns ``{}``, which must never be shown as empty options (7.3).
OPTIONS_ROLES = frozenset({"manager", "admin"})

ERROR_CODES = frozenset({
    "addon_not_found",
    "bounded_output_exceeded",
    "capability_unavailable",
    "indeterminate_dispatch",
    "invalid_request",
    "invalid_response",
    "operation_rejected",
    "permission_failure",
    "self_identity_unavailable",
    "self_target_refused",
    "supervisor_unavailable",
    "validate_timeout",
})

ADDON_STATES = frozenset({"started", "stopped", "startup", "error", "unknown"})
VERSION_RELATIONS = frozenset({
    "newer_available", "equal", "store_older", "not_comparable", "unknown",
})

_SAFE_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}\Z")
# Supervisor's own slug grammar (RE_SLUG, ``[-_.A-Za-z0-9]+``), for a listed
# add-on only (A2-R1-04): an installed slug may carry uppercase letters or
# periods. Every request by slug (info, stats, options, writes) still takes
# ``_SAFE_SLUG`` through ``validate_slug``, so a wider slug is listed but never
# sent.
_LISTED_SLUG = re.compile(r"[-_.A-Za-z0-9]{1,128}\Z")
_FIELD_NAME = re.compile(r"[a-z0-9_]{1,64}\Z")
_SAFE_TEXT = re.compile(r"[^\x00-\x1f\x7f-\x9f]{1,512}\Z")
_VERSION_TEXT = re.compile(r"[^\x00-\x20\x7f-\x9f]{1,64}\Z")
_NUMERIC_VERSION = re.compile(r"v?(\d{1,9}(?:\.\d{1,9}){0,7})\Z")
TEXT_CAP = 200

_ADDON_TEXT_FIELDS = ("name", "description", "repository")
_ADDON_FIELDS = frozenset(
    {"slug", "version", "version_latest", "update_available", "state", *_ADDON_TEXT_FIELDS}
)
_STATS_FIELDS = ("cpu_percent", "memory_usage", "memory_limit", "memory_percent")


class SupervisorAddonError(Exception):
    """A closed failure. Never carries Supervisor text or a refused value."""

    def __init__(
        self,
        code: str,
        *,
        dispatched: bool = False,
        response_received: bool = False,
        status: int | None = None,
        error_envelope: bool = False,
    ) -> None:
        if code not in ERROR_CODES:
            code = "invalid_response"
        super().__init__(code)
        self.code = code
        self.dispatched = dispatched
        self.response_received = response_received
        self.status = status
        # True only when the body was Supervisor's own error envelope: a
        # definitive refusal, as opposed to a proxy or aiohttp answer.
        self.error_envelope = error_envelope


class TransportFailure(Exception):
    """The real transport could not complete one request.

    ``sent`` is False only when the connection was never established, so
    nothing can have reached Supervisor.
    """

    def __init__(self, *, sent: bool, timeout: bool = False) -> None:
        super().__init__("transport_failure")
        self.sent = sent
        self.timeout = timeout


@dataclass(frozen=True)
class AddonRequest:
    """One request for the transport: a closed route plus validated values."""

    route_key: str
    method: str
    template: str
    values: tuple[str, ...]
    body: Mapping[str, Any] | None
    timeout_seconds: float
    max_bytes: int


Transport = Callable[[AddonRequest], Awaitable[tuple[int, bytes]]]
BeforeDispatch = Callable[[], None | Awaitable[None]]


@dataclass(frozen=True)
class WithheldNames:
    names: tuple[str, ...] = ()
    overflow: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"fields_withheld": list(self.names), "fields_withheld_overflow": self.overflow}


@dataclass(frozen=True)
class AddonRecord:
    """The allowlisted projection of one installed add-on."""

    slug: str
    name: str | None
    description: str | None
    repository: str | None
    state: str
    installed_version: str | None
    latest_version: str | None
    version_relation: str
    update_available: bool | None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "repository": self.repository,
            "state": self.state,
            "installed": True,
            "installed_version": self.installed_version,
            "latest_version": self.latest_version,
            "version_relation": self.version_relation,
        }
        # Supervisor's flag is reported only next to both versions and the
        # relation that explains it, never alone (design §1.1 C6).
        if self.update_available is not None:
            out["update_available"] = self.update_available
        return out


@dataclass(frozen=True)
class AddonListing:
    addons: tuple[AddonRecord, ...]
    withheld: WithheldNames


@dataclass(frozen=True)
class AddonInfo:
    record: AddonRecord
    withheld: WithheldNames


@dataclass(frozen=True)
class StatsCollection:
    stats: Mapping[str, Mapping[str, float | None]]
    withheld: tuple[str, ...]
    unavailable: tuple[str, ...]


@dataclass(frozen=True)
class AddonOptionsSnapshot:
    """One raw ``info`` read for the options gateway (O4 S1/S2, O6).

    ``options`` and ``schema`` are Supervisor's raw values: only the options
    gateway classifies them (``providers/addon_options.py``), and they are
    never in a repr.
    """

    record: AddonRecord
    version: str | None
    options: dict[str, Any] = field(repr=False)
    schema: list[Any] | None = field(repr=False)


@dataclass(frozen=True)
class OptionsValidation:
    """Supervisor's validate answer: ``valid`` and ``pwned`` only, never text."""

    valid: bool
    pwned: bool | None


@dataclass(frozen=True)
class AddonDispatch:
    """Confirmed Supervisor acceptance of one lifecycle POST."""

    action: str
    slug: str
    status: int
    response_evidence_hash: str
    evidence: Mapping[str, Any] = field(default_factory=dict)


def provider_evidence(action: str) -> dict[str, Any]:
    """Code-owned provider evidence for one lifecycle action."""

    if action not in SLUG_ACTIONS and action not in ("self_restart", "set_addon_options"):
        raise ValueError("unknown add-on action")
    return {
        "provider": PROVIDER_ID,
        "provider_contract_model": PROVIDER_CONTRACT_MODEL,
        "provider_operation": f"supervisor_rest_addon_{action}",
        "transport": TRANSPORT,
        "argument_constraints": {
            "action": action,
            "other_actions_allowed": False,
            "arbitrary_arguments_allowed": False,
        },
        "fallback": "none",
        "fallback_occurred": False,
    }


def health_snapshot(configured: bool) -> dict[str, Any]:
    """Code-owned provider health (A1-04): nothing remote is probed."""

    return {
        "provider": PROVIDER_ID,
        "provider_contract": PROVIDER_CONTRACT_MODEL,
        "configured": configured,
        "operational_status": "available" if configured else "unavailable",
        "fallback": "none",
        "fallback_count": 0,
        "fallback_policy": "none",
    }


def version_relation(installed: str | None, latest: str | None) -> str:
    """Compare installed with latest without guessing.

    A missing version is ``unknown``. Equal strings are ``equal``. Otherwise
    both must be dotted numeric versions (an optional leading ``v``); any
    other text is ``not_comparable``: string inequality is not ordering.
    """

    if installed is None or latest is None:
        return "unknown"
    if installed == latest:
        return "equal"
    left = _numeric_version(installed)
    right = _numeric_version(latest)
    if left is None or right is None:
        return "not_comparable"
    width = max(len(left), len(right))
    left += (0,) * (width - len(left))
    right += (0,) * (width - len(right))
    if left == right:
        return "equal"
    return "newer_available" if right > left else "store_older"


def _numeric_version(value: str) -> tuple[int, ...] | None:
    match = _NUMERIC_VERSION.fullmatch(value)
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def route_for(key: Any, values: Iterable[Any] = ()) -> Any:
    """Return the issued route for ``key``, built from its own literal.

    An unknown key, or a value count the route does not take, has no
    builder: nothing is requested.
    """

    spec = ROUTES.get(key) if isinstance(key, str) else None
    values = tuple(values)
    if spec is None or len(values) != (1 if spec.slug_bound else 0):
        raise SupervisorAddonError("invalid_request")
    return _ROUTE_BUILDERS[key](*values)


def validate_slug(value: Any) -> str:
    """Return a Supervisor slug, refusing ``self`` in any case first."""

    if type(value) is not str:
        raise SupervisorAddonError("invalid_request")
    if value.casefold() == "self":
        raise SupervisorAddonError("self_target_refused")
    if not _SAFE_SLUG.fullmatch(value):
        raise SupervisorAddonError("invalid_request")
    return value


class SupervisorAddonClient:
    """Closed-route Supervisor add-on reads and single-send lifecycle POSTs."""

    def __init__(
        self,
        *,
        transport: Transport,
        read_timeout_seconds: float = 10.0,
        update_timeout_seconds: float = UPDATE_TIMEOUT_SECONDS,
        stats_call_budget_seconds: float = STATS_CALL_BUDGET_SECONDS,
    ) -> None:
        low, high = READ_TIMEOUT_BOUNDS
        self._transport = transport
        self._read_timeout = max(low, min(float(read_timeout_seconds), high))
        self._update_timeout = max(1.0, min(float(update_timeout_seconds), UPDATE_TIMEOUT_SECONDS))
        self._stats_budget = max(1.0, float(stats_call_budget_seconds))

    # --- reads -------------------------------------------------------------

    async def list_addons(self) -> AddonListing:
        data = await self._read("list", ())
        items = data.get("addons")
        if not isinstance(items, list):
            raise SupervisorAddonError("invalid_response", response_received=True)
        if len(items) > MAX_ADDONS:
            raise SupervisorAddonError("bounded_output_exceeded", response_received=True)
        withheld = _WithheldCollector()
        records = []
        seen = set()
        for item in items:
            record = _project_addon(item, withheld)
            if record.slug in seen:
                raise SupervisorAddonError("invalid_response", response_received=True)
            seen.add(record.slug)
            records.append(record)
        return AddonListing(tuple(records), withheld.result())

    async def addon_info(self, slug: Any) -> AddonInfo:
        slug = validate_slug(slug)
        data = await self._read("info", (slug,))
        withheld = _WithheldCollector()
        record = _project_addon(data, withheld)
        if record.slug != slug:
            raise SupervisorAddonError("invalid_response", response_received=True)
        return AddonInfo(record, withheld.result())

    async def self_info(self) -> AddonInfo:
        """The Engineering add-on's own identity, or ``self_identity_unavailable``."""

        try:
            data = await self._read("self_info", ())
            withheld = _WithheldCollector()
            return AddonInfo(_project_addon(data, withheld), withheld.result())
        except SupervisorAddonError as exc:
            raise SupervisorAddonError(
                "self_identity_unavailable", response_received=exc.response_received
            ) from None

    async def supervisor_version(self) -> str | None:
        data = await self._read("supervisor_info", ())
        return _version_text(data.get("version"))

    async def options_role_allowed(self) -> bool:
        """True only when Engineering's own role reads options in full (7.3)."""

        data = await self._read("self_info", ())
        role = data.get("hassio_role")
        return type(role) is str and role in OPTIONS_ROLES

    async def options_read_context(self) -> tuple[AddonRecord, bool]:
        """Engineering's own record and whether its role reads options in
        full, from one ``self_info`` read; ``self_identity_unavailable`` when
        the read fails (O2, O9, 7.3)."""

        try:
            data = await self._read("self_info", ())
            record = _project_addon(data, _WithheldCollector())
        except SupervisorAddonError as exc:
            raise SupervisorAddonError(
                "self_identity_unavailable", response_received=exc.response_received
            ) from None
        role = data.get("hassio_role")
        return record, type(role) is str and role in OPTIONS_ROLES

    async def options_snapshot(self, slug: Any) -> AddonOptionsSnapshot:
        """One raw ``info`` read of another add-on's options and UI schema.

        The response must be for ``slug``, its options a dict and its schema
        a list or ``None``; anything else is ``invalid_response``.
        """

        slug = validate_slug(slug)
        data = await self._read("info", (slug,), timeout=OPTIONS_INFO_TIMEOUT_SECONDS)
        record = _project_addon(data, _WithheldCollector())
        options = data.get("options")
        schema = data.get("schema")
        if (
            record.slug != slug
            or not isinstance(options, dict)
            or not (schema is None or isinstance(schema, list))
        ):
            raise SupervisorAddonError("invalid_response", response_received=True)
        return AddonOptionsSnapshot(record, record.installed_version, options, schema)

    async def addon_stats(self, slug: Any) -> dict[str, float | None]:
        slug = validate_slug(slug)
        data = await self._read("stats", (slug,))
        return {name: _stat_number(data.get(name)) for name in _STATS_FIELDS}

    async def collect_stats(self, started_slugs: Iterable[str]) -> StatsCollection:
        """Stats for at most 32 started add-ons, at most 4 requests in flight.

        Slugs past the cap are named in ``withheld``. A slug whose request
        fails, or is still pending when the whole-call budget ends, is named
        in ``unavailable``; no partial body is ever used.
        """

        ordered = list(dict.fromkeys(started_slugs))
        selected = ordered[:STATS_STARTED_CAP]
        withheld = tuple(ordered[STATS_STARTED_CAP:])
        gate = asyncio.Semaphore(STATS_CONCURRENCY)

        async def one(slug: str) -> dict[str, float | None]:
            async with gate:
                return await self.addon_stats(slug)

        tasks = {slug: asyncio.ensure_future(one(slug)) for slug in selected}
        if tasks:
            _done, pending = await asyncio.wait(tasks.values(), timeout=self._stats_budget)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        stats: dict[str, Mapping[str, float | None]] = {}
        unavailable = []
        for slug, task in tasks.items():
            if task.cancelled() or task.exception() is not None:
                unavailable.append(slug)
            else:
                stats[slug] = task.result()
        return StatsCollection(stats, withheld, tuple(unavailable))

    # --- lifecycle ---------------------------------------------------------

    async def dispatch(
        self,
        action: str,
        slug: Any,
        *,
        self_slug: str | None,
        before_dispatch: BeforeDispatch | None = None,
    ) -> AddonDispatch:
        """Send one start, stop, restart or update POST for another add-on.

        ``self_slug`` is the Engineering add-on's own slug from
        ``self_info``. Without it nothing is sent. The Engineering add-on is
        never a target here: its restart goes through ``restart_self``.
        """

        if action not in SLUG_ACTIONS:
            raise SupervisorAddonError("invalid_request")
        slug = validate_slug(slug)
        if type(self_slug) is not str or not _SAFE_SLUG.fullmatch(self_slug):
            raise SupervisorAddonError("self_identity_unavailable")
        if slug == self_slug:
            raise SupervisorAddonError("self_target_refused")
        body = UPDATE_BODY if action == "update" else None
        timeout = self._update_timeout if action == "update" else ACTION_TIMEOUT_SECONDS
        return await self._post(action, (slug,), slug, body, timeout, before_dispatch)

    async def validate_options(
        self, slug: Any, candidate: Mapping[str, Any], *, self_slug: str | None
    ) -> OptionsValidation:
        """Post the bare candidate once to ``options/validate`` (O3).

        Planning only: nothing is stored, so this is not a provider send.
        Supervisor's ``message`` is never read.
        """

        slug = self._other_addon(slug, self_slug)
        if not isinstance(candidate, dict):
            raise SupervisorAddonError("invalid_request")
        request = self._request(
            "options_validate", (slug,), candidate, VALIDATE_TIMEOUT_SECONDS
        )
        try:
            status, raw = await self._transport(request)
        except SupervisorAddonError:
            raise
        except TransportFailure as exc:
            raise SupervisorAddonError(
                "validate_timeout" if exc.timeout else "supervisor_unavailable"
            ) from None
        except (asyncio.TimeoutError, TimeoutError):
            raise SupervisorAddonError("validate_timeout") from None
        except (aiohttp.ClientError, OSError):
            raise SupervisorAddonError("supervisor_unavailable") from None
        _check_response_type(status, raw)
        if status != 200:
            raise SupervisorAddonError(
                _read_status_code(status, raw, slug_bound=True),
                response_received=True,
                status=status,
            )
        if len(raw) > request.max_bytes:
            raise SupervisorAddonError(
                "bounded_output_exceeded", response_received=True, status=status
            )
        data = _envelope_data(raw)
        valid = data.get("valid")
        if type(valid) is not bool or "pwned" not in data:
            raise SupervisorAddonError("invalid_response", response_received=True)
        pwned = data["pwned"]
        if pwned is not None and type(pwned) is not bool:
            raise SupervisorAddonError("invalid_response", response_received=True)
        return OptionsValidation(valid, pwned)

    async def set_addon_options(
        self,
        slug: Any,
        options: Mapping[str, Any],
        *,
        self_slug: str | None,
        before_dispatch: BeforeDispatch | None = None,
    ) -> AddonDispatch:
        """Send exactly one ``POST /addons/{slug}/options`` (O4 step 6).

        A 4xx carrying Supervisor's error envelope is a definitive refusal
        (``operation_rejected``); anything else that is not ok is
        ``indeterminate_dispatch``. Nothing is ever resent.
        """

        slug = self._other_addon(slug, self_slug)
        if not isinstance(options, dict):
            raise SupervisorAddonError("invalid_request")
        try:
            return await self._post(
                "options",
                (slug,),
                slug,
                {"options": options},
                OPTIONS_TIMEOUT_SECONDS,
                before_dispatch,
            )
        except SupervisorAddonError as exc:
            if not exc.dispatched or (
                exc.status is not None
                and 400 <= exc.status < 500
                and exc.error_envelope
            ):
                raise
            raise SupervisorAddonError(
                "indeterminate_dispatch",
                dispatched=True,
                response_received=exc.response_received,
                status=exc.status,
            ) from None

    def _other_addon(self, slug: Any, self_slug: str | None) -> str:
        slug = validate_slug(slug)
        if type(self_slug) is not str or not _SAFE_SLUG.fullmatch(self_slug):
            raise SupervisorAddonError("self_identity_unavailable")
        if slug == self_slug:
            raise SupervisorAddonError("self_target_refused")
        return slug

    async def restart_self(
        self, *, expected_slug: str, before_dispatch: BeforeDispatch | None = None
    ) -> AddonDispatch:
        """Restart the Engineering add-on through the caller-relative route only."""

        if type(expected_slug) is not str or not _SAFE_SLUG.fullmatch(expected_slug):
            raise SupervisorAddonError("self_identity_unavailable")
        return await self._post(
            "self_restart", (), expected_slug, None, ACTION_TIMEOUT_SECONDS, before_dispatch
        )

    # --- one request -------------------------------------------------------

    def _request(
        self, key: str, values: tuple[str, ...], body: Mapping[str, Any] | None, timeout: float
    ) -> AddonRequest:
        spec = ROUTES[key]
        if spec.slug_bound != bool(values) or len(values) > 1:
            raise SupervisorAddonError("invalid_request")
        return AddonRequest(
            route_key=key,
            method=spec.method,
            template=spec.template,
            values=values,
            body=dict(body) if body is not None else None,
            timeout_seconds=timeout,
            max_bytes=spec.max_bytes,
        )

    async def _read(
        self, key: str, values: tuple[str, ...], *, timeout: float | None = None
    ) -> dict[str, Any]:
        request = self._request(
            key, values, None, self._read_timeout if timeout is None else timeout
        )
        try:
            status, body = await self._transport(request)
        except SupervisorAddonError:
            raise
        except (TransportFailure, asyncio.TimeoutError, TimeoutError, aiohttp.ClientError, OSError):
            raise SupervisorAddonError("supervisor_unavailable") from None
        _check_response_type(status, body)
        if status != 200:
            raise SupervisorAddonError(
                _read_status_code(status, body, slug_bound=bool(values)),
                response_received=True,
                status=status,
            )
        if len(body) > request.max_bytes:
            raise SupervisorAddonError("bounded_output_exceeded", response_received=True, status=status)
        return _envelope_data(body)

    async def _post(
        self,
        key: str,
        values: tuple[str, ...],
        slug: str,
        body: Mapping[str, Any] | None,
        timeout: float,
        before_dispatch: BeforeDispatch | None = None,
    ) -> AddonDispatch:
        request = self._request(key, values, body, timeout)
        # A1-02: the transport's own refusals (route, self slug, path
        # registry, token) run here, before the caller records a dispatch.
        # A transport that cannot check first cannot post.
        precheck = getattr(self._transport, "precheck", None)
        if not callable(precheck):
            raise SupervisorAddonError("capability_unavailable")
        precheck(request)
        # Every check is done. ``before_dispatch`` records the caller's
        # intent; an exception there propagates, so nothing is sent.
        if before_dispatch is not None:
            prepared = before_dispatch()
            if inspect.isawaitable(prepared):
                await prepared
        mark_provider_send()
        try:
            status, raw = await self._transport(request)
        except SupervisorAddonError as exc:
            if exc.dispatched:
                raise
            # The send is marked: a refusal now is not provable as unsent.
            raise SupervisorAddonError("indeterminate_dispatch", dispatched=True) from None
        except TransportFailure:
            # Past the boundary every failure without a response is uncertain,
            # an unconnected one included: the caller reads back, never resends.
            raise SupervisorAddonError("indeterminate_dispatch", dispatched=True) from None
        except (asyncio.TimeoutError, TimeoutError, aiohttp.ClientError, OSError):
            raise SupervisorAddonError("indeterminate_dispatch", dispatched=True) from None
        _check_response_type(status, raw)
        if status == 200 and len(raw) <= request.max_bytes:
            try:
                ok = _is_ok_envelope(raw)
            except SupervisorAddonError:
                ok = False
            if ok:
                return AddonDispatch(
                    action=key,
                    slug=slug,
                    status=status,
                    response_evidence_hash=hashlib.sha256(raw).hexdigest(),
                    evidence=provider_evidence("set_addon_options" if key == "options" else key),
                )
        raise SupervisorAddonError(
            _post_status_code(status, raw, slug_bound=bool(values)),
            dispatched=True,
            response_received=True,
            status=status,
            error_envelope=_supervisor_error_envelope(raw),
        )


# --- status mapping ---------------------------------------------------------


def _check_response_type(status: Any, body: Any) -> None:
    if type(status) is not int or type(body) is not bytes:
        raise SupervisorAddonError("invalid_response", response_received=True)


def _supervisor_error_envelope(body: bytes) -> bool:
    """True when the body is Supervisor's own JSON error envelope."""

    try:
        payload = strict_json_loads(body)
    except (TypeError, ValueError, UnicodeError, RecursionError):
        return False
    return isinstance(payload, dict) and payload.get("result") == "error"


def _read_status_code(status: int, body: bytes, *, slug_bound: bool) -> str:
    if status in (401, 403):
        return "permission_failure"
    if status in (404, 405):
        # aiohttp's own 404 for an unregistered route has no Supervisor
        # envelope; Supervisor's "app not installed" carries one.
        if status == 404 and slug_bound and _supervisor_error_envelope(body):
            return "addon_not_found"
        return "capability_unavailable"
    if 400 <= status < 500:
        return "operation_rejected"
    return "supervisor_unavailable"


def _post_status_code(status: int, body: bytes, *, slug_bound: bool) -> str:
    if status in (401, 403):
        return "permission_failure"
    if status in (404, 405):
        if status == 404 and slug_bound and _supervisor_error_envelope(body):
            return "addon_not_found"
        return "capability_unavailable"
    if 400 <= status < 500:
        return "operation_rejected"
    # 5xx, an oversize body or a 200 without an "ok" envelope: the action
    # may have run. The caller reads the add-on back; nothing is resent.
    return "indeterminate_dispatch"


def _parse(body: bytes) -> object:
    try:
        return strict_json_loads(body)
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise SupervisorAddonError("invalid_response", response_received=True) from None


def _envelope_data(body: bytes) -> dict[str, Any]:
    payload = _parse(body)
    if (
        not isinstance(payload, dict)
        or payload.get("result") != "ok"
        or not isinstance(payload.get("data"), dict)
    ):
        raise SupervisorAddonError("invalid_response", response_received=True)
    return payload["data"]


def _is_ok_envelope(body: bytes) -> bool:
    payload = _parse(body)
    return isinstance(payload, dict) and payload.get("result") == "ok"


# --- projection -------------------------------------------------------------


class _WithheldCollector:
    def __init__(self) -> None:
        self._names: set[str] = set()
        self._unnamed = 0

    def add(self, key: Any) -> None:
        if isinstance(key, str) and _FIELD_NAME.fullmatch(key):
            self._names.add(key)
        else:
            self._unnamed += 1

    def result(self) -> WithheldNames:
        ordered = sorted(self._names)
        named = tuple(ordered[:MAX_WITHHELD_NAMES])
        return WithheldNames(named, len(ordered) - len(named) + self._unnamed)


def _project_addon(raw: Any, withheld: _WithheldCollector) -> AddonRecord:
    if not isinstance(raw, dict):
        raise SupervisorAddonError("invalid_response", response_received=True)
    for key in raw:
        if key not in _ADDON_FIELDS:
            withheld.add(key)
    slug = raw.get("slug")
    if type(slug) is not str or not _LISTED_SLUG.fullmatch(slug):
        raise SupervisorAddonError("invalid_response", response_received=True)
    texts = {}
    for name in _ADDON_TEXT_FIELDS:
        value = raw.get(name)
        if value is None:
            texts[name] = None
        elif isinstance(value, str) and _SAFE_TEXT.fullmatch(value):
            texts[name] = value[:TEXT_CAP]
        else:
            texts[name] = None
            withheld.add(name)
    state = raw.get("state")
    if state not in ADDON_STATES:
        state = "unknown"
    installed = _version_text(raw.get("version"))
    latest = _version_text(raw.get("version_latest"))
    relation = version_relation(installed, latest)
    flag = raw.get("update_available")
    update_available = (
        flag if type(flag) is bool and installed is not None and latest is not None else None
    )
    return AddonRecord(
        slug=slug,
        name=texts["name"],
        description=texts["description"],
        repository=texts["repository"],
        state=state,
        installed_version=installed,
        latest_version=latest,
        version_relation=relation,
        update_available=update_available,
    )


def _version_text(value: Any) -> str | None:
    return value if isinstance(value, str) and _VERSION_TEXT.fullmatch(value) else None


def _stat_number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


# --- the real transport -----------------------------------------------------


class SupervisorRestTransport:
    """One aiohttp request per call to ``http://supervisor``.

    The URL comes only from ``rest_path``/``request_url``. No redirect,
    proxy, decompression or transport-level retry; the body is read in
    bounded chunks up to one byte past the route's cap.
    """

    def __init__(self, *, token_source: Callable[[], str], base_url: str | None = None) -> None:
        self.token_source = token_source
        self._base_url = base_url or SUPERVISOR_BASE_URL

    def precheck(self, request: AddonRequest) -> None:
        """Run every refusal ``__call__`` can raise before a connection.

        The client calls this before ``before_dispatch`` and
        ``mark_provider_send`` (A1-02), so a forged route, a ``self`` slug,
        a route the path registry refuses or a missing token is refused
        before the caller records a dispatch. ``__call__`` repeats it.
        """

        self._checked(request)

    def _checked(self, request: AddonRequest) -> tuple[str, str]:
        spec = ROUTES.get(request.route_key)
        if spec is None or (spec.method, spec.template) != (request.method, request.template):
            raise SupervisorAddonError("invalid_request")
        if spec.slug_bound and any(
            type(value) is not str or value.casefold() == "self" for value in request.values
        ):
            # A slug route never carries ``self`` in any case: the Engineering
            # add-on is reached only on its own literal self routes.
            raise SupervisorAddonError("self_target_refused")
        try:
            url = request_url(
                self._base_url, route_for(request.route_key, request.values), request.method
            )
        except UnsafeRequestPathError:
            # The path registry does not admit this route (or method): the
            # route is unavailable to Engineering, and nothing was sent.
            raise SupervisorAddonError("capability_unavailable") from None
        token = self.token_source()
        if not token:
            raise SupervisorAddonError("permission_failure")
        return url, token

    async def __call__(self, request: AddonRequest) -> tuple[int, bytes]:
        url, token = self._checked(request)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        payload = None if request.body is None else json.dumps(dict(request.body)).encode()
        if payload is not None:
            headers["Content-Type"] = "application/json"

        async def no_transport_retry(req, handler):
            # One wire attempt: aiohttp may otherwise retry an idempotent request.
            try:
                return await handler(req)
            except aiohttp.ClientConnectorError as exc:
                raise TransportFailure(sent=False) from exc
            except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError) as exc:
                raise TransportFailure(sent=True) from exc

        telemetry = current_telemetry()
        started = time.perf_counter()
        if telemetry:
            telemetry.begin_ha_attempt(started)
        timed_out = False
        outcome = "failed"
        try:
            async with asyncio.timeout(request.timeout_seconds):
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=request.timeout_seconds),
                    auto_decompress=False,
                    trust_env=False,
                    middlewares=(no_transport_retry,),
                ) as session:
                    async with session.request(
                        request.method, url, headers=headers, data=payload, allow_redirects=False
                    ) as response:
                        body = bytearray()
                        while len(body) <= request.max_bytes:
                            chunk = await response.content.read(request.max_bytes + 1 - len(body))
                            if not chunk:
                                break
                            body.extend(chunk)
                        outcome = "complete" if response.status == 200 else "failed"
                        return response.status, bytes(body)
        except TransportFailure:
            raise
        except (asyncio.TimeoutError, TimeoutError) as exc:
            timed_out = True
            raise TransportFailure(sent=True, timeout=True) from exc
        except aiohttp.ClientConnectorError as exc:
            raise TransportFailure(sent=False) from exc
        except (aiohttp.ClientError, OSError) as exc:
            raise TransportFailure(sent=True) from exc
        finally:
            finished = time.perf_counter()
            duration = round((finished - started) * 1000, 3)
            METRICS.record_ha(duration, timeout=timed_out)
            if telemetry:
                telemetry.ha_duration_ms += duration
                telemetry.finish_ha_attempt(finished)
                telemetry.timeout_occurred = telemetry.timeout_occurred or timed_out
                telemetry.endpoint_categories.add("supervisor_addons")
            METRICS.record_provider_result(PROVIDER_ID, outcome, dispatched=True)


__all__ = [
    "ACTION_TIMEOUT_SECONDS",
    "AddonDispatch",
    "AddonInfo",
    "AddonListing",
    "AddonRecord",
    "AddonRequest",
    "ERROR_CODES",
    "MAX_WITHHELD_NAMES",
    "PROVIDER_CONTRACT_MODEL",
    "PROVIDER_ID",
    "ROUTES",
    "STATS_CONCURRENCY",
    "STATS_STARTED_CAP",
    "StatsCollection",
    "SupervisorAddonClient",
    "SupervisorAddonError",
    "SupervisorRestTransport",
    "TransportFailure",
    "UPDATE_BODY",
    "UPDATE_TIMEOUT_SECONDS",
    "VERSION_RELATIONS",
    "health_snapshot",
    "provider_evidence",
    "validate_slug",
    "version_relation",
]
