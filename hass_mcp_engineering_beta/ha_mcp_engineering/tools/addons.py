"""Public read-only installed add-on inventory (HAMCP-809, release 2.19.0 A2).

``ha_get_app`` keeps its name and moves from the delegated ha-mcp read to an
Engineering-native read of Supervisor through the closed-route client in
``providers/supervisor_addons.py``: one ``GET /addons`` per call, no per-add-on
info call, and stats only on request for at most 32 started add-ons on the
returned page, at most 4 in flight. Add-on ``options`` and every other field
outside the allowlist are dropped at the parse boundary and named in
``fields_withheld``. Nothing is dispatched to an upstream and nothing falls
back to one.

``include_options`` (HAMCP-809 A2, design O2) adds one add-on's options to
a one-slug read: never with a continuation offset, never for Engineering's
own add-on (``self``, its slug, or one that cannot be told apart from it) or
an add-on whose logs Engineering withholds, and only when Engineering's role
reads options in full. Values are shown only where the reviewed classifier
in ``providers/addon_options.py`` allows; the rest are withheld by path or
count, and ``secret_set.redact_tree`` runs over the whole response.

Every field taken from Supervisor is untrusted text (#793 r1 H2, beta.23
parity): the whole response passes ``sanitize_untrusted_data`` with
Engineering's known secrets, with or without options. A redaction makes the
read partial, is summarized in ``metadata.redaction`` and adds the gateway's
redaction warning; a field the sanitizer cannot screen fails the read with
``invalid_response``. The raw values stay inside the read for the
self-identity comparison and are never returned.

The read needs no Core lease (``supervisor_api_only``), so add-ons can be
listed while Core is down. Engineering sends no store reload, so
``latest_version`` is what Supervisor last saw (``store_freshness: unknown``).

The argument boundary is closed (slug, include_stats, include_options,
offset, limit) and is
checked on the raw arguments before SDK coercion; a refused value is never
reflected. Every failure is a closed code and carries no Supervisor text.
"""

from __future__ import annotations

import logging
import os
import re
import time
from copy import deepcopy
from typing import Any

from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations

from ..errors import ErrorCode, GovernanceError
from ..logging_config import log_event
from ..models import FailureResponse
from ..models.responses import dump_json_with_truncation
from .. import secret_paths, secret_set
from ..providers import addon_options
from ..providers import routing as provider_routing
from ..providers import supervisor_addons
from ..providers.models import ProviderCapability
from ..request_context import current_request_id, current_telemetry
from ..sanitization import redaction_summary, sanitize_untrusted_data
from ..tool_framework import run_structured, timing_since
from . import compatibility

_LOGGER = logging.getLogger(__name__)

NAME = "ha_get_app"
TITLE = "List Installed Add-ons"
SUMMARY = "Returned the installed add-on inventory."
DATA_PROVIDERS = (supervisor_addons.PROVIDER_ID,)
FAILURE_ERROR = "AddonInventoryReadError"

# The delegated tool's slug contract, unchanged; the slug is only compared
# with the listed slugs and never enters a request.
SLUG_PATTERN = r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$"
_SLUG = re.compile(SLUG_PATTERN)
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_OFFSET = supervisor_addons.MAX_ADDONS
STORE_FRESHNESS = "unknown"

PUBLIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "slug": {
            "anyOf": [{"type": "string", "pattern": SLUG_PATTERN}, {"type": "null"}],
            "default": None,
            "description": "Return only this installed add-on (filtered by Engineering).",
        },
        "include_stats": {
            "type": "boolean",
            "default": False,
            "description": (
                "Include CPU and memory statistics for started add-ons on the "
                "returned page (at most 32; the rest are named in stats_withheld)."
            ),
        },
        "include_options": {
            "type": "boolean",
            "default": False,
            "description": (
                "Include this add-on's classified options. Needs slug and "
                "offset 0; values that may be credentials are withheld."
            ),
        },
        "offset": {
            "type": "integer",
            "minimum": 0,
            "maximum": MAX_OFFSET,
            "default": 0,
            "description": "Index of the first add-on to return; use next_offset to page.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_LIMIT,
            "default": DEFAULT_LIMIT,
            "description": "Add-ons per page (1-100).",
        },
    },
}

# sha256 of the canonical JSON (sorted keys, compact separators) of
# PUBLIC_SCHEMA; a schema change must change this pin in review.
PUBLIC_SCHEMA_SHA256 = "5444cf3a7bba6c3759aca9cb4f8de4f944ab8f13cda2bc7bc675b190184af5e2"

DESCRIPTION = (
    "List installed Home Assistant add-ons (apps) from Supervisor (read-only).\n"
    "- One Supervisor add-on list read per call; slug filters it inside "
    "Engineering. Pages with offset and limit (1-100, default 50); "
    "data.next_offset is the next page's offset or null.\n"
    "- Each add-on: slug, name, description, repository, state, version "
    "(= installed_version), installed_version, latest_version and "
    "version_relation (newer_available, equal, store_older, not_comparable, "
    "unknown). update_available appears only next to both versions.\n"
    "- latest_version is what Supervisor last saw; Engineering does not "
    "refresh the add-on store (data.store_freshness is unknown).\n"
    "- Add-on options and every field outside the allowlist are not "
    "returned; their names are listed in data.fields_withheld.\n"
    "- include_options (with slug, offset 0) adds that add-on's options: "
    "options_shown (path and value) only for values the reviewed classifier "
    "allows; options_withheld names each withheld path with its state "
    "(set/empty) and reason, never its value; unnamed withheld paths are "
    "counted. Engineering's own add-on and the ha-mcp app are refused "
    "(target_refused); a Supervisor role that cannot read options in full "
    "gives capability_unavailable.\n"
    "- include_stats adds CPU and memory statistics for at most 32 started "
    "add-ons on the page; the rest are named in data.stats_withheld and a "
    "failed sample is named in data.warnings (stats_unavailable:<slug>).\n"
    "- Works while Home Assistant Core is down. No write, service call, "
    "store reload or upstream dispatch."
)

PAGE_SHORTENED_WARNING = (
    "The page was shortened to fit the response bound; continue from next_offset."
)
# The upstream read gateway's text (beta.23 parity, #793 r1 H2).
REDACTION_WARNING = (
    "Sensitive values in the untrusted upstream response were redacted; "
    "the result is not complete."
)
# The response envelope (timing, metadata, warnings) is far below this.
_ENVELOPE_RESERVE = 4_000

ANNOTATIONS = ToolAnnotations(
    title=TITLE, readOnlyHint=True, destructiveHint=False, idempotentHint=True,
    openWorldHint=False,
)

INVALID_REQUEST = "invalid_request"
ADDON_NOT_FOUND = "addon_not_found"
CAPABILITY_UNAVAILABLE = "capability_unavailable"
SUPERVISOR_UNAVAILABLE = "supervisor_unavailable"
BOUNDED_OUTPUT_EXCEEDED = "bounded_output_exceeded"
PERMISSION_FAILURE = "permission_failure"
INVALID_RESPONSE = "invalid_response"
TARGET_REFUSED = "target_refused"
SELF_IDENTITY_UNAVAILABLE = "self_identity_unavailable"
OPTIONS_BOUNDS_EXCEEDED = "options_bounds_exceeded"

# code -> (failure category, fixed public message)
FAILURES: dict[str, tuple[str, str]] = {
    INVALID_REQUEST: (
        "invalid_request",
        "Arguments are slug (an add-on slug or null), include_stats (boolean), "
        "include_options (boolean; needs slug and offset 0), offset (0-1000) "
        "and limit (1-100).",
    ),
    TARGET_REFUSED: (
        "invalid_request",
        "Engineering does not read the options of this add-on.",
    ),
    SELF_IDENTITY_UNAVAILABLE: (
        "provider_unavailable",
        "Engineering could not confirm its own add-on identity, so it read no options.",
    ),
    OPTIONS_BOUNDS_EXCEEDED: (
        "provider_invalid_response",
        "The add-on options are larger than Engineering's bound; none were returned.",
    ),
    ADDON_NOT_FOUND: ("resource_not_found", "The requested installed add-on was not found."),
    CAPABILITY_UNAVAILABLE: (
        "provider_unsupported",
        "Supervisor does not offer the add-on route Engineering reads.",
    ),
    SUPERVISOR_UNAVAILABLE: ("provider_unavailable", "Supervisor did not complete the add-on read."),
    BOUNDED_OUTPUT_EXCEEDED: (
        "provider_invalid_response",
        "The Supervisor add-on list is larger than Engineering's bound.",
    ),
    PERMISSION_FAILURE: ("provider_prohibited", "Supervisor refused Engineering's add-on read."),
    INVALID_RESPONSE: (
        "provider_invalid_response",
        "The Supervisor add-on list did not match the reviewed shape.",
    ),
}
RETRYABLE_CODES = frozenset({SUPERVISOR_UNAVAILABLE})


def _supervisor_token() -> str:
    return os.environ.get("SUPERVISOR_TOKEN", "")


def _known_secrets() -> tuple[str, ...]:
    token = _supervisor_token()
    return secret_set.union((token,) if token else ())


def _client_factory() -> supervisor_addons.SupervisorAddonClient:
    return supervisor_addons.SupervisorAddonClient(
        transport=supervisor_addons.SupervisorRestTransport(token_source=_supervisor_token)
    )


def _is_int(value: Any) -> bool:
    return type(value) is int


def validate_arguments(arguments: Any) -> tuple[dict[str, Any] | None, str | None]:
    """``(values, None)`` when accepted, else ``(None, "invalid_request")``.

    The refused value is never part of the result.
    """

    if type(arguments) is not dict or not set(arguments) <= set(PUBLIC_SCHEMA["properties"]):
        return None, INVALID_REQUEST
    slug = arguments.get("slug")
    if slug is not None and (type(slug) is not str or not _SLUG.fullmatch(slug)):
        return None, INVALID_REQUEST
    include_stats = arguments.get("include_stats", False)
    if type(include_stats) is not bool:
        return None, INVALID_REQUEST
    offset = arguments.get("offset", 0)
    if not _is_int(offset) or not 0 <= offset <= MAX_OFFSET:
        return None, INVALID_REQUEST
    limit = arguments.get("limit", DEFAULT_LIMIT)
    if not _is_int(limit) or not 1 <= limit <= MAX_LIMIT:
        return None, INVALID_REQUEST
    include_options = arguments.get("include_options", False)
    if type(include_options) is not bool:
        return None, INVALID_REQUEST
    # One add-on, never a continuation: a bulk options read is impossible.
    if include_options and (slug is None or offset != 0):
        return None, INVALID_REQUEST
    return {"slug": slug, "include_stats": include_stats,
            "include_options": include_options, "offset": offset, "limit": limit}, None


def audit_parameters(parameters: Any) -> dict:
    """Closed audit values: the validated arguments, or the refusal and field names."""

    values, refusal = validate_arguments(parameters)
    if refusal is not None:
        known = set(PUBLIC_SCHEMA["properties"])
        given = parameters if type(parameters) is dict else {}
        return {"validation": "rejected",
                "argument_fields": sorted(known.intersection(given)),
                "unknown_fields_present": any(key not in known for key in given),
                "provider": "engineering", "fallback": "none"}
    return {**values, "provider": "engineering", "fallback": "none"}


def addons_policy_allows_read() -> bool:
    """The route is Engineering-native with no fallback (HAMCP-809)."""

    decision = provider_routing.routing_for_tool(NAME)
    return (
        decision.capability == ProviderCapability.CONFIGURATION_DEFINITIONS
        and decision.route == provider_routing.CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def _response_limit() -> int:
    return min(60_000, compatibility.SETTINGS.response_size_limit)


def _metadata() -> dict[str, Any]:
    return {"provider": "engineering", "data_providers": list(DATA_PROVIDERS),
            "fallback": "none", "fallback_occurred": False}


def _failure(code: str, started: float) -> str:
    if code not in FAILURES:
        code = SUPERVISOR_UNAVAILABLE
    category, message = FAILURES[code]
    telemetry = current_telemetry()
    if telemetry:
        telemetry.error_code = code
        telemetry.result_status = "failure"
        telemetry.completeness = "failed"
        if code == ADDON_NOT_FOUND:
            # The gateway's audit class for a missing add-on (#793 r1 H1).
            telemetry.audit_context["outcome_class"] = "domain_outcome"
    return FailureResponse(
        operation=NAME,
        error=FAILURE_ERROR,
        error_code=code,
        message=message,
        details={"failure_category": category},
        retryable=code in RETRYABLE_CODES,
        metadata=_metadata(),
        timing=timing_since(started),
        request_id=current_request_id(),
    ).to_json(_response_limit())


def _options_target_refused(slug: str) -> bool:
    """O9 and e9 before any request: ``self`` and the withheld-log add-ons."""

    return slug.casefold() == "self" or secret_paths.is_withheld_addon_slug(slug)


def _indistinguishable(record: supervisor_addons.AddonRecord,
                       own: supervisor_addons.AddonRecord) -> bool:
    """True for Engineering's own slug, or an add-on that cannot be told
    apart from it (the lifecycle gateway's rule)."""

    return record.slug == own.slug or (
        record.name == own.name
        and record.installed_version == own.installed_version
        and (own.repository is None or record.repository is None
             or record.repository == own.repository)
    )


async def _read_options(client, listed: supervisor_addons.AddonRecord) -> dict[str, Any] | str:
    """The O2 options output for ``listed``, or a closed failure code."""

    try:
        own, role_allowed = await client.options_read_context()
    except supervisor_addons.SupervisorAddonError as exc:
        return exc.code
    if _indistinguishable(listed, own):
        return TARGET_REFUSED
    if not role_allowed:
        # T21: a lesser role reads ``options: {}``; never shown as empty.
        return CAPABILITY_UNAVAILABLE
    try:
        snapshot = await client.options_snapshot(listed.slug)
    except supervisor_addons.SupervisorAddonError as exc:
        return exc.code
    if _indistinguishable(snapshot.record, own):
        return TARGET_REFUSED
    try:
        addon_options.check_bounds(snapshot.options, snapshot.schema)
        classification = addon_options.classify(
            listed.slug, snapshot.version, snapshot.options, snapshot.schema
        )
    except addon_options.OptionsRefusal as exc:
        return OPTIONS_BOUNDS_EXCEEDED if exc.code == "options_bounds_exceeded" else INVALID_RESPONSE
    output = classification.output()
    # Path names come from the Supervisor schema: untrusted text (#793 r1 H2).
    paths = sanitize_untrusted_data([entry["path"] for entry in output["options_shown"]],
                                    known_secrets=_known_secrets())
    if paths.failed_closed:
        return INVALID_RESPONSE
    telemetry = current_telemetry()
    if telemetry:
        # Counts and shown paths only; never a value (O2).
        telemetry.audit_context["addon_options_read"] = {
            "shown_paths": paths.value,
            "shown_omitted": output.get("options_shown_omitted", 0),
            "withheld_named": len(output["options_withheld"]),
            "withheld_overflow": sum(output["options_withheld_overflow"].values()),
            "withheld_unnamed": sum(output["options_withheld_unnamed"].values()),
        }
    return output


def _app(record: supervisor_addons.AddonRecord) -> dict[str, Any]:
    projected = record.as_dict()
    app: dict[str, Any] = {}
    for key, value in projected.items():
        app[key] = value
        if key == "installed":
            # The delegated tool's field, kept for existing callers.
            app["version"] = record.installed_version
    return app


def _page_data(page, listing, values, total, summary, stats, warnings_for,
               options=None) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    offset = values["offset"]
    end = offset + len(page)
    next_offset = end if end < total else None
    apps = []
    for record in page:
        app = _app(record)
        if values["include_stats"]:
            app["stats"] = dict(stats.stats[record.slug]) if record.slug in stats.stats else None
        if options is not None:
            app["options"] = deepcopy(options)
        apps.append(app)
    data: dict[str, Any] = {
        "success": True,
        "count": len(apps),
        "total_count": total,
        "offset": offset,
        "limit": values["limit"],
        "next_offset": next_offset,
        "truncated": next_offset is not None,
        "apps": apps,
        "summary": summary,
        **listing.withheld.as_dict(),
    }
    on_page = {record.slug for record in page}
    if values["include_stats"]:
        data["stats_withheld"] = [slug for slug in stats.withheld if slug in on_page]
    data["warnings"] = sorted(warnings_for(on_page))
    data["store_freshness"] = STORE_FRESHNESS
    # Every Supervisor field is untrusted text (#793 r1 H2).
    screened = sanitize_untrusted_data(data, known_secrets=_known_secrets())
    if screened.failed_closed or type(screened.value) is not dict:
        return None  # Fail closed: the caller reports invalid_response.
    data = screened.value
    redaction = redaction_summary(screened)
    partial = (bool(data["warnings"]) or bool(data.get("stats_withheld"))
               or (options is not None and options.get("truncated") is not False)
               or redaction is not None)
    data["completeness"] = "partial" if partial else "complete"
    if options is not None:
        # The backstop over the whole options response (O2).
        data = secret_set.redact_tree(data)
    return data, redaction


async def ha_get_app(arguments: Any) -> str:
    """One native inventory read; every refusal and failure is a closed code."""

    started = time.perf_counter()
    values, refusal = validate_arguments(arguments)
    if refusal is not None:
        return _failure(refusal, started)
    if values["include_options"] and _options_target_refused(values["slug"]):
        return _failure(TARGET_REFUSED, started)
    metadata = {**_metadata(), "upstream_calls": 0}
    if not addons_policy_allows_read():
        async def prohibited():
            raise GovernanceError(ErrorCode.PROVIDER_PROHIBITED)
        return await run_structured(NAME, SUMMARY, prohibited, metadata=metadata,
                                    response_limit=_response_limit())
    client = _client_factory()
    try:
        listing = await client.list_addons()
    except supervisor_addons.SupervisorAddonError as exc:
        return _failure(exc.code, started)
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(_LOGGER, logging.WARNING, "addon_inventory_read_failed",
                  "Add-on inventory read failed unexpectedly.",
                  context={"error_type": type(exc).__name__})
        return _failure(SUPERVISOR_UNAVAILABLE, started)

    records = list(listing.addons)
    running = sum(1 for record in records if record.state == "started")
    summary = {
        "total_installed": len(records),
        "running": running,
        "stopped": len(records) - running,
        "updates_available": sum(1 for record in records if record.update_available is True),
    }
    if values["slug"] is not None:
        records = [record for record in records if record.slug == values["slug"]]
        if not records:
            return _failure(ADDON_NOT_FOUND, started)
    total = len(records)
    page = records[values["offset"]:values["offset"] + values["limit"]]

    options = None
    if values["include_options"]:
        options = await _read_options(client, page[0])
        if isinstance(options, str):
            return _failure(options, started)

    stats = supervisor_addons.StatsCollection({}, (), ())
    if values["include_stats"]:
        stats = await client.collect_stats(
            record.slug for record in page if record.state == "started"
        )

    def warnings_for(on_page):
        return [f"stats_unavailable:{slug}" for slug in stats.unavailable if slug in on_page]

    budget = _response_limit() - _ENVELOPE_RESERVE

    def build(count: int) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        return _page_data(page[:count], listing, values, total, summary, stats, warnings_for,
                          options)

    def fits(data: dict[str, Any]) -> bool:
        return not dump_json_with_truncation(data, budget)[1]

    built = build(len(page))
    if built is None:
        return _failure(INVALID_RESPONSE, started)
    data, redaction = built
    shortened = False
    if not fits(data):
        # Keep whole add-ons only: the largest prefix of the page that fits.
        low, high, fitting = 0, len(page) - 1, None
        while low < high:
            middle = (low + high + 1) // 2
            built = build(middle)
            if built is None:
                return _failure(INVALID_RESPONSE, started)
            if fits(built[0]):
                low, fitting = middle, built
            else:
                high = middle - 1
        if fitting is None:
            return _failure(BOUNDED_OUTPUT_EXCEEDED, started)
        data, redaction = fitting
        shortened = True
        # A shortened page never claims to be complete.
        data["completeness"] = "partial"

    warnings = [PAGE_SHORTENED_WARNING] if shortened else []
    if redaction is not None:
        metadata["redaction"] = redaction
        warnings.append(REDACTION_WARNING)
    completeness = data["completeness"]
    telemetry = current_telemetry()
    if telemetry:
        telemetry.completeness = completeness
        telemetry.result_status = "partial" if completeness == "partial" else "success"
    metadata["completeness"] = completeness
    return await run_structured(NAME, SUMMARY, lambda: data, metadata=metadata,
                                warnings=warnings, response_limit=_response_limit())


class NativeAddonInventoryTool(Tool):
    """The advertised schema is the reviewed one; the boundary validates the
    raw arguments, so the SDK never coerces or discards a field."""

    async def run(self, arguments: dict[str, Any], context: Any = None,
                  convert_result: bool = False) -> Any:
        del context
        rendered = await ha_get_app(arguments)
        return self.fn_metadata.convert_result(rendered) if convert_result else rendered


def registered_tool() -> Tool:
    async def placeholder(**arguments):
        del arguments
        raise RuntimeError("native_addon_inventory_placeholder_must_not_execute")

    base = Tool.from_function(placeholder, name=NAME, description=DESCRIPTION,
                              annotations=ANNOTATIONS)
    return NativeAddonInventoryTool(
        fn=base.fn, name=base.name, description=base.description,
        parameters=deepcopy(PUBLIC_SCHEMA), fn_metadata=base.fn_metadata,
        is_async=True, context_kwarg=None, annotations=ANNOTATIONS,
    )
