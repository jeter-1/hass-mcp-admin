"""Correlated secret-path authentication, routing, rate limiting, and audit."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import ipaddress
import json
import logging
import re
import threading
import time
from typing import Callable

from .audit import (
    AUTH_FAILURE_EVENT,
    AUTH_FAILURE_THROTTLED_EVENT,
    RATE_LIMITED_EVENT,
    AuditLogger,
    AuditRecord,
)
from .capabilities import (
    capability_for_tool,
    delegated_tools_admitted,
    reviewed_delegated_read_names,
)
from .configuration import Settings
from .inbound_security import bounded_request_id, compile_policy
from .errors import ErrorCode, error_definition
from .fan.audit import request_summary as _fan_request_summary
from .power.service import request_summary as _power_request_summary
from .helper_value.service import request_summary as _helper_value_request_summary
from .device_configuration.service import request_summary as _device_configuration_request_summary
from .ha_core_readmission.routes import (
    CORE_REQUIREMENT_UNMAPPED,
    CORE_ROUTE_DELEGATED,
    CORE_ROUTE_UNMAPPED,
    StaticCoreRoute,
    AVAILABILITY_EXPOSURE_OPERATIONS,
    AVAILABILITY_EXPOSURE_TOOL,
    PENDING_ADMISSION_TOOLS,
    pending_admission_selection,
    StaticToolTargetRefused,
    static_tool_core_route,
    static_tool_target,
)
from .ha_core_readmission.models import SURFACE as CORE_PROVIDER
from .ha_core_readmission.runtime import core_recovery_window
from .logging_config import get_logger, log_event
from .models import FailureResponse, Timing
from .observability import METRICS
from .providers.dispatch import CANONICAL_DISPATCHER
from .providers.routing import requires_prevalidation_enforcement
from .identifiers import AUTOMATION_CONFIG_ID_PATTERN
from . import trace_path_summary
from .trace_snapshots import contracts as trace_contracts
from .trace_snapshots.service import identifier_cleared as trace_identifier_cleared
from .request_context import (
    RequestTelemetry,
    begin_request,
    current_telemetry,
    end_request,
    screened_session_label,
)


MAX_BUCKET_STORE_SIZE = 1000
MAX_MCP_OUTCOME_CAPTURE_BYTES = 1_100_000
UNKNOWN_CLIENT_IDENTITY = "unknown"
UPSTREAM_VERSION_AUDIT_PATTERN = re.compile(
    r"^(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})\."
    r"(?:0|[1-9][0-9]{0,3})(?:-[0-9A-Za-z.-]{1,64})?"
    r"(?:\+[0-9A-Za-z.-]{1,64})?$"
)


_DELEGATED_CORE_ROUTE = StaticCoreRoute(CORE_ROUTE_DELEGATED)


def _gateway_core_route(
    tool_name: str,
    parameters: dict,
    capability: dict,
) -> StaticCoreRoute:
    """Return the gateway Core admission decision for one tools/call name."""

    if (
        capability.get("category") == "upstream_read_gateway"
        and capability.get("status") == "delegated"
    ):
        # A currently published delegated read.  Its exact Core requirements
        # are acquired by the upstream read gateway before dispatch, and its
        # catalog entry is withheld when that authority is unavailable.
        return _DELEGATED_CORE_ROUTE
    return static_tool_core_route(tool_name, parameters)


def _diagnostic_tool_name(tool_name: object) -> str:
    """Return a tools/call name as diagnostic logs may record it.

    A non-string name (refused by the SDK) has no tool audit shape and is
    untrusted, so logs record only its bounded JSON type, never the value.
    """

    if isinstance(tool_name, str):
        return tool_name
    return f"non_string_tool_name:{type(tool_name).__name__}"


_SDK_SESSION_MODULE = "mcp.shared.session"
_SDK_RAW_DIAGNOSTIC_PREFIXES = (
    "Failed to validate request: ",
    "Message that failed validation: ",
    "Failed to validate notification: ",
)
_SDK_VALIDATION_SUMMARY = re.compile(
    r"^[0-9]{1,4} validation errors? for [A-Za-z][A-Za-z0-9_]{0,63}$"
)


class SdkRequestDiagnosticFilter(logging.Filter):
    """Keep raw request values out of the pinned SDK's validation warnings.

    The SDK session logs a refused request (for example a non-string
    tools/call name) to the root logger with the request's raw values
    embedded in the message.  Those records keep only a bounded summary: the
    validation error count and model name, never a value.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.module != "session" or not record.pathname.replace(
            "\\", "/"
        ).endswith("/" + _SDK_SESSION_MODULE.replace(".", "/") + ".py"):
            return True
        message = record.msg if isinstance(record.msg, str) else ""
        prefix = next(
            (item for item in _SDK_RAW_DIAGNOSTIC_PREFIXES
             if message.startswith(item)),
            None,
        )
        if prefix is None:
            return True
        first_line = message[len(prefix):].split("\n", 1)[0]
        summary = (
            first_line
            if _SDK_VALIDATION_SUMMARY.fullmatch(first_line)
            else "unclassified"
        )
        record.msg = f"{prefix}{summary}; raw request values suppressed"
        record.args = ()
        return True


def install_sdk_request_diagnostic_filter() -> None:
    """Install the SDK diagnostic filter on the root logger exactly once."""

    root = logging.getLogger()
    if not any(
        isinstance(item, SdkRequestDiagnosticFilter) for item in root.filters
    ):
        root.addFilter(SdkRequestDiagnosticFilter())


TRACE_SNAPSHOT_TOOLS = frozenset({
    "capture_automation_trace", "list_trace_snapshots", "get_trace_snapshot",
    "set_automation_trace_watch",
})

# HAMCP-528: every registered tool whose input schema has a continuation
# cursor argument, by argument name. Its audit records ``<name>_present`` as
# a bool and never the cursor itself, whichever audit shape the tool has.
# tests/test_hamcp528_list_cursor.py derives this map from the registered
# schemas, so a new cursor tool missing here fails the suite.
CONTINUATION_CURSOR_ARGUMENTS = {
    **{
        name: ("cursor",)
        for name in (
            "automation_reliability_analysis", "capture_automation_baseline",
            "change_impact_analysis", "compare_automation_baselines",
            "configuration_integrity_analysis", "dashboard_integrity_analysis",
            "entity_dependency_analysis", "get_audit_log", "get_automation_trace",
            "get_backup_inventory", "get_calendar_events", "get_change_plan", "get_helper_settings",
            "get_history_slices", "get_incident_logs", "get_integration_inspection", "get_overview",
            "get_script_trace", "get_statistics", "get_system_health", "get_todo_items", "get_trace_snapshot",
            "get_unregistered_entities", "handoff_generation",
            "incident_correlation", "list_assistant_exposure", "list_automations", "list_categories",
            "list_change_plans", "list_config_entries", "list_config_flows", "list_dashboard_resources",
            "list_dashboards", "list_dead_entities", "list_devices",
            "list_entity_registry", "list_execution_tasks", "list_groups",
            "list_helpers", "list_labels", "list_persons", "list_repairs", "list_scenes",
            "list_themes", "list_todo_lists", "list_trace_snapshots",
            "list_zones", "search_entities", "search_services",
        )
    },
    "list_capabilities": ("detail_cursor",),
}
# Any cursor-named argument, mapped or not, never keeps its value in audit.
_CURSOR_ARGUMENT_NAME = re.compile(r"(?:[A-Za-z0-9_]+_)?cursor")
# HAMCP-528: the registered input schema's character cap for each cursor
# above, where it has one. A tool not named here has no schema cap; its own
# check bounds the cursor after SDK validation.
CONTINUATION_CURSOR_MAX_CHARS = {
    **{name: 102 for name in ("capture_automation_baseline", "compare_automation_baselines",
                              "get_trace_snapshot")},
    "list_trace_snapshots": 114,
    **{
        name: 2048
        for name in (
            "dashboard_integrity_analysis", "get_automation_trace", "get_backup_inventory",
            "get_calendar_events", "get_change_plan", "get_helper_settings", "get_integration_inspection",
            "get_overview", "get_script_trace", "get_statistics", "get_system_health", "get_todo_items",
            "get_unregistered_entities", "list_assistant_exposure", "list_automations",
            "list_categories",
            "list_change_plans", "list_config_entries", "list_config_flows", "list_dashboard_resources",
            "list_dashboards", "list_dead_entities", "list_devices",
            "list_entity_registry",
            "list_execution_tasks", "list_groups", "list_helpers", "list_labels", "list_persons", "list_repairs",
            "list_scenes",
            "list_themes", "list_todo_lists", "list_zones", "search_entities", "search_services",
        )
    },
    **{name: 4096 for name in ("get_history_slices", "get_incident_logs")},
    "handoff_generation": 8192,
}
# Tools whose registered cursor schema also admits null.
NULLABLE_CONTINUATION_CURSOR_TOOLS = frozenset({"get_history_slices", "get_incident_logs"})


def _cursor_arguments_admitted(tool_name, parameters):
    """False when a present cursor would fail the tool's registered schema.

    The SDK's own argument error quotes the rejected value back to the
    caller, so such a cursor is refused here first, with a fixed reply.
    """

    limit = CONTINUATION_CURSOR_MAX_CHARS.get(tool_name)
    for name in CONTINUATION_CURSOR_ARGUMENTS.get(tool_name, ()):
        if name not in parameters:
            continue
        value = parameters[name]
        if value is None and tool_name in NULLABLE_CONTINUATION_CURSOR_TOOLS:
            continue
        if type(value) is not str:
            return False
        if limit is not None and len(value) > limit:
            return False
    return True


def _cursor_audit_parameters(tool_name, parameters, audit_parameters):
    """``audit_parameters`` without cursor values, with each presence flag.

    A presence flag a tool's own audit block already set is kept.
    """

    audit = {
        key: value
        for key, value in audit_parameters.items()
        if not (isinstance(key, str) and _CURSOR_ARGUMENT_NAME.fullmatch(key))
    }
    for name in CONTINUATION_CURSOR_ARGUMENTS.get(tool_name, ()):
        audit.setdefault(f"{name}_present", bool(parameters.get(name)))
    return audit


# HAMCP-540 / HAMCP-861: the names and identifiers an audit row may hold.
_AUDIT_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,256}\Z")
# Two arguments whose legitimate values are wider than that: a registry
# unique_id (list_entity_registry takes any printable text of this length) and
# a delegated repository_id, which may be "owner/repo".
_AUDIT_MAX_UNIQUE_ID = 255
_AUDIT_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")
_AUDIT_MAX_ARGUMENT_FIELDS = 64


def _advertised_arguments(tool_name):
    """The argument names the registered tool advertises.

    Empty for an unregistered tool or a failed lookup, so the row is still
    written and holds no caller-chosen name.
    """

    try:
        from .tools.registry import _SDK_TOOLS

        tool = _SDK_TOOLS.get(tool_name)
        return frozenset(tool.parameters["properties"]) if tool else frozenset()
    except Exception:
        return frozenset()


def _audit_argument_fields(parameters, advertised):
    """The advertised argument names sent, and whether any other was sent."""

    audit = {
        "argument_fields": sorted(advertised.intersection(parameters))[
            :_AUDIT_MAX_ARGUMENT_FIELDS
        ],
    }
    if not advertised.issuperset(parameters):
        audit["unknown_fields_present"] = True
    return audit


def _audit_identifier_name(key):
    """Whether an argument name holds an identifier (``include_*`` is a flag)."""

    return key == "addon_slug" or (
        key.endswith("_id") and not key.startswith("include_")
    )


def _audit_identifier_shaped(key, text):
    """Whether ``text`` has the form of an identifier for this argument."""

    if key == "unique_id":
        return 0 < len(text) <= _AUDIT_MAX_UNIQUE_ID and text.isprintable()
    if key == "repository_id" and _AUDIT_REPOSITORY.fullmatch(text):
        return True
    return _AUDIT_IDENTIFIER.fullmatch(text) is not None


def _audit_identifiers(parameters, advertised, known_secrets):
    """The advertised identifiers sent, each whole or not at all.

    Returns the kept identifiers and whether one was withheld: too long,
    not in the argument's form, not a string or an integer, or changed
    by the shared trace screen. ``None`` and ``""`` name nothing.
    """

    kept, withheld = {}, False
    for key, value in parameters.items():
        if key not in advertised or not _audit_identifier_name(key):
            continue
        if value is None or value == "":
            continue
        text = str(value) if type(value) in (str, int) else ""
        if _audit_identifier_shaped(key, text) and trace_identifier_cleared(
            text, known_secrets
        ):
            kept[key] = text
        else:
            withheld = True
    return kept, withheld


def _audit_allowlisted(parameters, names, advertised, identifiers):
    """``names`` as sent, without an identifier the audit screen withheld."""

    return {
        key: parameters[key]
        for key in names
        if key in parameters
        and key in advertised
        and (key in identifiers or not _audit_identifier_name(key))
    }


def _integrity_audit_parameters(parameters):
    """The ``configuration_integrity_analysis`` audit row.

    Raw signed cursors and finding evidence never enter audit. HAMCP-764 adds
    the HAMCP-748 inputs, each only when passed and only in a validated form:
    ``counts_only`` as a bool, ``group_by`` as a supported value (or ``""``),
    ``severities`` filtered to the supported severities in their declared
    order. Any other value is recorded as ``"unsupported"`` and never copied.
    """

    from .integrity.models import SEVERITIES
    from .integrity.service import GROUP_BY_VALUES

    audit = {
        key: parameters[key]
        for key in (
            "source_types",
            "finding_types",
            "include_orphan_candidates",
            "detail_level",
            "limit",
            "refresh_index",
        )
        if key in parameters
    }
    audit["cursor_present"] = bool(parameters.get("cursor"))
    if "counts_only" in parameters:
        counts_only = parameters["counts_only"]
        audit["counts_only"] = (
            counts_only if isinstance(counts_only, bool) else "unsupported"
        )
    if "group_by" in parameters:
        group_by = parameters["group_by"]
        audit["group_by"] = (
            group_by if group_by in ("", *GROUP_BY_VALUES) else "unsupported"
        )
    if "severities" in parameters:
        severities = parameters["severities"]
        audit["severities"] = (
            [severity for severity in SEVERITIES if severity in severities]
            if isinstance(severities, (list, tuple))
            else "unsupported"
        )
    return audit


def _dashboard_config_audit_parameters(parameters):
    """The ``get_dashboard_config`` audit row; HAMCP-594 adds the slice.

    ``view`` and ``card_path`` are kept only when the provider's own checks
    accept them (``card_path`` also needs a valid ``view``); any other value,
    or an absent one, is recorded as ``None`` and never copied.
    """

    from .providers.core_dashboard import (
        _parse_selection_card_path, _validate_selection_view,
    )

    view, card_path = parameters.get("view"), parameters.get("card_path")
    try:
        _validate_selection_view(view)
    except ValueError:
        view = None
    try:
        _parse_selection_card_path(card_path, view)
    except ValueError:
        card_path = None
    return {
        "url_path": str(parameters.get("url_path", ""))[:256],
        "force_reload": bool(parameters.get("force_reload", True)),
        "view": view,
        "card_path": card_path,
        "provider": "direct_ha_api",
    }


def _dashboard_refusal_url_path(url_path):
    """HAMCP-594 (Q-E2): the refusal row's ``url_path``, or ``None``.

    Kept only when the provider's canonical ``url_path`` check accepts it;
    rejected text is never copied.
    """

    from .providers.core_dashboard import _validate_dashboard_url_path

    try:
        _validate_dashboard_url_path(url_path)
    except ValueError:
        return None
    return url_path


def _trace_snapshot_audit_parameters(tool_name, parameters, known_secrets=()):
    """Bounded HAMCP-225 audit shape; a value is kept only when it is valid.

    An identifier the shared trace screen withholds is never copied; its
    field is ``None`` and ``identifiers_withheld`` is set (review H2).
    """

    withheld = False

    def matched(key, pattern):
        nonlocal withheld
        value = parameters.get(key)
        if type(value) is not str or not pattern.fullmatch(value):
            return None
        if not trace_identifier_cleared(value, known_secrets):
            withheld = True
            return None
        return value

    def bounded_int(key, default, low, high):
        value = parameters.get(key, default)
        return value if type(value) is int and low <= value <= high else None

    def filter_paths():
        # HAMCP-750 (J-C3): a valid filter, each path screened like an identifier.
        nonlocal withheld
        value = parameters.get("path_filter")
        if not trace_contracts.valid_path_filter(value):
            return None
        if not all(trace_identifier_cleared(path, known_secrets) for path in value):
            withheld = True
            return None
        return list(value)

    audit = {"profile": "automation-trace-snapshot-v1", "provider": "engineering", "fallback": "none"}
    if tool_name == "capture_automation_trace":
        flag = parameters.get("include_condition_failures", False)
        note = parameters.get("note", "")
        audit.update(
            automation_id=matched("automation_id", AUTOMATION_CONFIG_ID_PATTERN),
            run_id_present=bool(parameters.get("run_id")),
            run_id=matched("run_id", trace_contracts.RUN_ID),
            include_condition_failures=flag if type(flag) is bool else None,
            note_present=bool(note),
        )
    elif tool_name == "list_trace_snapshots":
        audit.update(
            automation_id=matched("automation_id", AUTOMATION_CONFIG_ID_PATTERN),
            limit=bounded_int("limit", 20, 1, trace_contracts.LIST_LIMIT),
            cursor_present=bool(parameters.get("cursor")),
            include_path=(parameters.get("include_path", False)
                          if type(parameters.get("include_path", False)) is bool else None),
        )
    elif tool_name == "get_trace_snapshot":
        view = parameters.get("view", trace_path_summary.DEFAULT_VIEW)
        audit.update(snapshot_id=matched("snapshot_id", trace_contracts.SNAPSHOT_ID),
                     cursor_present=bool(parameters.get("cursor")),
                     view=view if trace_path_summary.is_view(view) else None)
    else:
        action, mode = parameters.get("action"), parameters.get("mode", "failures")
        priority = parameters.get("priority")
        displace = parameters.get("displace", False)
        include_lapsed = parameters.get("include_lapsed", False)
        conditions = parameters.get("include_condition_failures", False)
        drop_snapshots = parameters.get("drop_snapshots", False)
        failures = parameters.get("filter_failures", False)
        audit.update(
            action=action if type(action) is str and action in trace_contracts.WATCH_ACTIONS else None,
            automation_id=matched("automation_id", AUTOMATION_CONFIG_ID_PATTERN),
            mode=mode if type(mode) is str and mode in trace_contracts.WATCH_MODES else None,
            duration_hours=bounded_int("duration_hours", trace_contracts.WATCH_DEFAULT_HOURS, 1,
                                       trace_contracts.WATCH_MAX_HOURS),
            priority=(priority if type(priority) is str
                      and priority in trace_contracts.WATCH_PRIORITIES else None),
            displace=displace if type(displace) is bool else None,
            include_lapsed=include_lapsed if type(include_lapsed) is bool else None,
            include_condition_failures=conditions if type(conditions) is bool else None,
            drop_snapshots=drop_snapshots if type(drop_snapshots) is bool else None,
            path_filter=filter_paths(),
            filter_failures=failures if type(failures) is bool else None,
            older_than_hours=bounded_int("older_than_hours", None, 1, trace_contracts.WATCH_MAX_HOURS),
        )
    audit["identifiers_withheld"] = withheld
    audit["argument_fields"] = sorted(str(key)[:64] for key in parameters
                                      if key in _TRACE_SNAPSHOT_FIELDS[tool_name])
    audit["unknown_fields_present"] = any(key not in _TRACE_SNAPSHOT_FIELDS[tool_name] for key in parameters)
    return audit


_TRACE_SNAPSHOT_FIELDS = {
    "capture_automation_trace": frozenset({"automation_id", "run_id", "include_condition_failures", "note"}),
    "list_trace_snapshots": frozenset({"automation_id", "limit", "cursor", "include_path"}),
    "get_trace_snapshot": frozenset({"snapshot_id", "cursor", "view"}),
    "set_automation_trace_watch": frozenset({"action", "automation_id", "mode", "duration_hours",
                                             "priority", "displace", "include_lapsed",
                                             "include_condition_failures", "drop_snapshots",
                                             "path_filter", "filter_failures", "older_than_hours"}),
}


def _session_label_audit(label: str | None) -> dict[str, object]:
    """HAMCP-602 (D8): the audit fields for a client-sent, non-authoritative label."""

    if label is None:
        return {}
    return {"session_label": label, "session_label_authoritative": False}


def _delegated_audit_attribution(
    telemetry: RequestTelemetry,
) -> dict[str, str]:
    version = telemetry.audit_context.get("upstream_version_evidence")
    identity = telemetry.audit_context.get("upstream_identity_status")
    return {
        "provider": "upstream_read_gateway",
        "classification": "automatic_read",
        "upstream_version_evidence": (
            version
            if version in {"compiled_exact", "signed_registry"}
            or (
                isinstance(version, str)
                and UPSTREAM_VERSION_AUDIT_PATTERN.fullmatch(version)
            )
            else "unknown"
        ),
        "upstream_identity_status": (
            identity
            if identity in {"accepted", "rejected"}
            else "unknown"
        ),
    }


def _jsonrpc_response_from_body(body: bytes) -> dict | None:
    """Return one bounded JSON-RPC response from JSON or SSE output."""

    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    candidates = []
    if "data:" in text:
        candidates.extend(
            line.removeprefix("data:").strip()
            for line in text.replace("\r", "").splitlines()
            if line.startswith("data:")
        )
    else:
        candidates.append(text.strip())
    for candidate in reversed(candidates):
        if not candidate:
            continue
        try:
            payload = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("jsonrpc") == "2.0":
            return payload
    return None


def _mcp_error_code(payload: dict) -> str | None:
    """Classify an MCP/JSON-RPC failure without retaining raw error text."""

    error = payload.get("error")
    if isinstance(error, dict):
        return (
            ErrorCode.INVALID_REQUEST.value
            if error.get("code") in {-32700, -32600, -32601, -32602}
            else ErrorCode.INTERNAL_SERVER_ERROR.value
        )
    result = payload.get("result")
    if not isinstance(result, dict) or result.get("isError") is not True:
        return None
    text = " ".join(
        str(item.get("text", ""))
        for item in result.get("content", [])
        if isinstance(item, dict) and item.get("type") == "text"
    ).lower()
    # HAMCP-582 (Q-H): the SDK says "N validation errors for" when more than
    # one field fails; that refusal is also value-free in the audit.
    if ("validation error for" in text or "validation errors for" in text
            or "unknown tool" in text):
        return ErrorCode.INVALID_REQUEST.value
    return ErrorCode.INTERNAL_SERVER_ERROR.value


def _structured_tool_failure_code(payload: dict) -> str | None:
    """Extract a stable Engineering failure code from an MCP tool result."""

    result = payload.get("result")
    if not isinstance(result, dict) or result.get("isError") is True:
        return None
    for item in result.get("content", []):
        if not isinstance(item, dict) or item.get("type") != "text":
            continue
        try:
            rendered = json.loads(item.get("text", ""))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(rendered, dict) or rendered.get("success") is not False:
            continue
        code = rendered.get("error_code")
        if isinstance(code, str) and code in {value.value for value in ErrorCode}:
            return code
    return None


class TokenBucket:
    def __init__(self, per_minute: float, burst: float):
        self.rate = per_minute / 60.0
        self.cap = burst
        self.tokens = burst
        self.last = time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.cap, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False

    def summary(self) -> dict[str, float]:
        return {"capacity": self.cap, "available_tokens": round(self.tokens, 2)}


class AuthenticatedMcpGateway:
    def __init__(
        self,
        app,
        settings: Settings,
        audit: AuditLogger,
        *,
        require_initial_catalog_reconciliation: bool = False,
        execution_readiness: Callable[[], dict[str, object]] | None = None,
        core_runtime=None,
    ):
        self.app = app
        self.settings = settings
        self.inbound_policy = compile_policy(
            settings.mcp_allowed_hosts, settings.mcp_allowed_origins, settings.port,
        )
        self.audit = audit
        self.prefix = f"/{settings.access_secret}"
        # HAMCP-191 H4: the inbound request ID is screened against the same
        # known secrets the governance service persists plans against.
        self._known_secrets = tuple(
            secret
            for secret in (settings.access_secret, getattr(settings, "ha_token", ""))
            if secret
        )
        self._initial_catalog_reconciliation_required = bool(
            require_initial_catalog_reconciliation
        )
        self._initial_catalog_reconciliation_complete = not (
            self._initial_catalog_reconciliation_required
        )
        # HAMCP-350: set once the bounded startup wait for the first ha-mcp
        # reconcile has elapsed. It admits authenticated MCP requests (the
        # Engineering-native catalog) but never marks the catalog reconciled.
        self._initial_catalog_deadline_elapsed = False
        self._catalog_readiness_lock = threading.Lock()
        self._execution_readiness = execution_readiness
        self._core_runtime = core_runtime
        self.clients: OrderedDict[str, TokenBucket] = OrderedDict()
        self.auth_failures: OrderedDict[str, TokenBucket] = OrderedDict()
        self._bucket_lock = threading.Lock()
        self._trusted_proxy_networks = tuple(
            ipaddress.ip_network(value, strict=False)
            for value in settings.trusted_proxy_cidrs
        )
        self.global_bucket = TokenBucket(
            settings.rate_limit_per_minute * 2, settings.rate_limit_burst * 2
        )
        self.logger = get_logger("gateway")
        install_sdk_request_diagnostic_filter()

    @property
    def initial_catalog_reconciliation_required(self) -> bool:
        return self._initial_catalog_reconciliation_required

    def mark_initial_catalog_reconciled(self) -> None:
        """Publish readiness only after the configured initial reconcile returns."""

        with self._catalog_readiness_lock:
            self._initial_catalog_reconciliation_complete = True

    def mark_initial_catalog_deadline_elapsed(self) -> None:
        """Accept MCP requests while the first reconcile keeps retrying.

        HAMCP-350: the delegated catalog stays unregistered until a later
        reconcile admits it, so a session opened now sees only the
        Engineering-native catalog. ``/ready`` stays pending until
        :meth:`mark_initial_catalog_reconciled`.
        """

        with self._catalog_readiness_lock:
            self._initial_catalog_deadline_elapsed = True

    def catalog_readiness_state(self) -> dict[str, bool | str]:
        with self._catalog_readiness_lock:
            complete = self._initial_catalog_reconciliation_complete
            deadline_elapsed = self._initial_catalog_deadline_elapsed
        request_ready = execution_ready = self._execution_readiness is None
        f3_status = "unavailable"
        if self._execution_readiness is not None:
            try:
                lifecycle = self._execution_readiness()
                request_ready = lifecycle.get("request_ready") is True
                execution_ready = lifecycle.get("execution_ready") is True
                if lifecycle.get("status") in {"initializing", "ready", "faulted"}:
                    f3_status = lifecycle["status"]
            except Exception:
                # Do not reveal exception text or turn an unavailable lifecycle
                # observation into a successful request/execution signal.
                request_ready = execution_ready = False
        ready = complete and request_ready
        state: dict[str, bool | str] = {
            "ready": ready,
            "accepting_mcp_requests": (
                (complete or deadline_elapsed) and request_ready
            ),
            "initial_reconciliation_required": (
                self._initial_catalog_reconciliation_required
            ),
            "initial_reconciliation_complete": complete,
            "initial_reconciliation_deadline_elapsed": deadline_elapsed,
            "status": (
                "ready" if ready and execution_ready
                else "ready_f3_execution_unavailable" if ready
                else "initial_reconciliation_pending" if not complete
                else "f3_execution_pending"
            ),
        }
        if self._execution_readiness is not None:
            state["f3_execution_ready"] = execution_ready
            state["f3_readiness_status"] = f3_status
        return state

    async def _respond_catalog_readiness(self, send, request_id: str, *, state=None) -> None:
        if state is None:
            state = self.catalog_readiness_state()
        await self._respond(
            send,
            200 if state["ready"] else 503,
            json.dumps(state, separators=(",", ":"), sort_keys=True).encode("utf-8"),
            request_id,
            b"application/json",
        )

    @staticmethod
    def _header(scope, wanted: bytes) -> str | None:
        for name, value in scope.get("headers", []):
            if name.lower() == wanted:
                return value.decode("latin-1")
        return None

    @staticmethod
    async def _respond(send, status: int, body: bytes, request_id: str, content_type=b"text/plain") -> None:
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type),
                (b"x-request-id", request_id.encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    def _pending_admission_details(self, tool_name, parameters) -> dict:
        """Name a runtime-only profile that no owner-signed registry admits yet.

        Covers 069B, and every ``PENDING_ADMISSION_TOOLS`` tool (165, 155,
        232, 145 and the script-trace reads).  Only the selected profile's
        own admission state is reported; other Core unavailability gets the
        generic refusal with only ``provider`` and ``core_capabilities``.
        """

        if self._core_runtime is None:
            return {}
        if tool_name in PENDING_ADMISSION_TOOLS:
            # HAMCP-329: a scene create reports its own create/delete profile.
            selected = pending_admission_selection(tool_name, parameters)
        elif tool_name != AVAILABILITY_EXPOSURE_TOOL or not isinstance(
            parameters, dict
        ):
            return {}
        else:
            selected = AVAILABILITY_EXPOSURE_OPERATIONS.get(
                parameters.get("operation")
            )
        if selected is None:
            return {}
        if self._core_runtime.route_status((selected[1],))["available"]:
            return {}
        return {
            "reason": "pending_signed_registry_admission",
            "reason_code": "pending_signed_registry_admission",
            "resource_type": selected[0],
            "core_capability": selected[1],
            "plan_created": False,
            "provider_dispatch_occurred": False,
        }

    def _core_recovery_details(self) -> dict:
        """Name an open Core restart window (HAMCP-498), or return ``{}``.

        The runtime's public health projection names that window, and
        ``core_recovery_window`` (shared with F3 applies, HAMCP-742) decides
        it.  A projection that cannot be read keeps the non-retryable
        refusal.
        """

        projection = getattr(self._core_runtime, "health_projection", None)
        if not callable(projection):
            return {}
        try:
            recovery = projection().get("recovery")
        except Exception:  # noqa: BLE001 - the generic refusal stands
            return {}
        return core_recovery_window(recovery)

    @classmethod
    async def _respond_mcp_tool_result(
        cls,
        send,
        *,
        rpc_id,
        rendered: str,
        request_id: str,
        is_error: bool = False,
    ) -> None:
        payload = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "content": [{"type": "text", "text": rendered}],
                "isError": is_error,
            },
        }
        body = (
            "event: message\r\n"
            f"data: {json.dumps(payload, separators=(',', ':'))}\r\n\r\n"
        ).encode("utf-8")
        await cls._respond(
            send,
            200,
            body,
            request_id,
            b"text/event-stream",
        )

    @staticmethod
    def _apply_mcp_outcome(telemetry, body: bytes) -> None:
        payload = _jsonrpc_response_from_body(body)
        if payload is None:
            return
        structured_code = _structured_tool_failure_code(payload)
        if structured_code:
            telemetry.error_code = structured_code
            telemetry.result_status = "failure"
            telemetry.completeness = telemetry.completeness or "failed"
            return
        mcp_code = _mcp_error_code(payload)
        if mcp_code:
            telemetry.error_code = telemetry.error_code or mcp_code
            telemetry.result_status = "failure"
            telemetry.completeness = telemetry.completeness or "failed"

    def _client_ip(self, scope) -> str:
        return resolve_client_address(
            scope,
            trust_cf_connecting_ip=self.settings.trust_cf_connecting_ip,
            trusted_proxy_networks=self._trusted_proxy_networks,
        )

    @staticmethod
    def _caller_id(client_ip: str) -> str:
        return hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:12]

    def _bucket(
        self,
        store: OrderedDict[str, TokenBucket],
        key: str,
        rate: float,
        burst: float,
    ) -> TokenBucket:
        # No await occurs while this lock is held. This keeps creation,
        # recency updates, and eviction atomic across concurrent ASGI tasks.
        with self._bucket_lock:
            existing = store.pop(key, None)
            if existing is not None:
                store[key] = existing
                return existing
            while len(store) >= MAX_BUCKET_STORE_SIZE:
                store.popitem(last=False)
            bucket = TokenBucket(rate, burst)
            store[key] = bucket
            return bucket

    def _audit_path(self, path: str) -> str:
        # The invalid path itself is credential material: it can contain either
        # the configured secret or an attacker-supplied candidate. Retain only a
        # fixed diagnostic shape so neither value enters the audit record.
        del path
        return "/<access_secret>/mcp"

    def rate_limiter_state(self) -> dict:
        return {
            "tracked_clients": len(self.clients),
            "tracked_auth_failures": len(self.auth_failures),
            "maximum_tracked_clients": MAX_BUCKET_STORE_SIZE,
            "forwarded_header_trust_enabled": self.settings.trust_cf_connecting_ip,
            "trusted_proxy_network_count": len(self._trusted_proxy_networks),
            "global": self.global_bucket.summary(),
        }

    async def _reject_inbound(self, scope, send, denial):
        telemetry, token = begin_request(
            bounded_request_id(scope.get("headers")),
            known_secrets=self._known_secrets,
        )
        try:
            telemetry.error_code = ErrorCode.INVALID_REQUEST.value
            telemetry.result_status = "failure"
            telemetry.completeness = "failed"
            telemetry.response_status = denial.status
            METRICS.record_error(telemetry.error_code)
            self.audit.write({
                "event": "inbound_request_rejected",
                "request_id": telemetry.request_id,
                "authenticated": False,
                "result_status": "rejected",
                "error_code": telemetry.error_code,
                "reason": denial.category,
                "response_status": denial.status,
            })
            return await self._respond(send, denial.status, denial.body, telemetry.request_id)
        finally:
            try:
                log_event(
                    self.logger, logging.INFO, "inbound_request_rejected",
                    "MCP inbound policy refused the request.",
                    context={"reason": denial.category, "response_status": denial.status,
                             "error_code": ErrorCode.INVALID_REQUEST.value},
                    secret=self.settings.access_secret,
                )
            finally:
                end_request(token)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            raise ValueError("unsupported_asgi_scope")
        denial = self.inbound_policy.check(scope.get("headers"))
        if denial is not None:
            return await self._reject_inbound(scope, send, denial)
        path = scope.get("path", "")
        telemetry, context_token = begin_request(
            self._header(scope, b"x-request-id"), known_secrets=self._known_secrets
        )
        request_id = telemetry.request_id
        client_ip = self._client_ip(scope)
        caller_id = self._caller_id(client_ip)
        telemetry.caller_id = caller_id
        telemetry.session_label = screened_session_label(
            self._header(scope, b"x-session-label"), known_secrets=self._known_secrets
        )
        tool_name = None
        log_tool_name = None
        rpc_method = None
        rpc = None
        operation_started = None
        parameters = {}
        capability = {}
        core_authority = None
        core_commits = None
        core_unmapped_refused = False
        core_unmapped_reason = CORE_REQUIREMENT_UNMAPPED
        response_capture = bytearray()
        authenticated_request_accepted = False
        try:
            if path == "/health":
                return await self._respond(send, 200, b"ok", request_id)
            if path == "/ready":
                return await self._respond_catalog_readiness(send, request_id)

            if not path.startswith(self.prefix + "/") and path != self.prefix:
                bucket = self._bucket(self.auth_failures, client_ip, 0.5, 5)
                status = 404 if bucket.allow() else 429
                code = (
                    ErrorCode.AUTHENTICATION_FAILURE
                    if status == 404
                    else ErrorCode.RATE_LIMIT_EXCEEDED
                )
                METRICS.record_error(code.value)
                self.audit.write({
                    "event": (
                        AUTH_FAILURE_EVENT
                        if status == 404
                        else AUTH_FAILURE_THROTTLED_EVENT
                    ),
                    "request_id": request_id,
                    "authenticated": False,
                    "caller_id": caller_id,
                    "path": self._audit_path(path),
                    "result_status": "rejected",
                    "error_code": code.value,
                })
                body = b"not found" if status == 404 else b"too many requests"
                return await self._respond(send, status, body, request_id)

            readiness = self.catalog_readiness_state()
            if not readiness["accepting_mcp_requests"]:
                telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
                telemetry.result_status = "failure"
                telemetry.completeness = "failed"
                telemetry.response_status = 503
                return await self._respond_catalog_readiness(send, request_id, state=readiness)

            client_bucket = self._bucket(
                self.clients,
                client_ip,
                self.settings.rate_limit_per_minute,
                self.settings.rate_limit_burst,
            )
            if not client_bucket.allow() or not self.global_bucket.allow():
                definition = error_definition(ErrorCode.RATE_LIMIT_EXCEEDED)
                telemetry.error_code = ErrorCode.RATE_LIMIT_EXCEEDED.value
                METRICS.record_error(telemetry.error_code)
                failure = FailureResponse(
                    operation="mcp_request",
                    error="RateLimitExceeded",
                    error_code=telemetry.error_code,
                    message=definition.message,
                    retryable=definition.retryable,
                    timing=Timing(total_ms=telemetry.total_duration_ms),
                    request_id=request_id,
                )
                self.audit.write({
                    "event": RATE_LIMITED_EVENT,
                    "request_id": request_id,
                    "authenticated": True,
                    "caller_id": caller_id,
                    "result_status": "rejected",
                    "error_code": telemetry.error_code,
                })
                return await self._respond(
                    send,
                    429,
                    failure.to_json(self.settings.response_size_limit).encode(),
                    request_id,
                    b"application/json",
                )

            authenticated_request_accepted = True
            new_receive = receive
            if scope.get("method") == "POST":
                chunks, more, total = [], True, 0
                request_oversized = False
                while more:
                    message = await receive()
                    chunks.append(message)
                    total += len(message.get("body", b""))
                    more = message.get("more_body", False)
                    if total > 2_000_000:
                        request_oversized = True
                        break
                body = b"".join(message.get("body", b"") for message in chunks)
                try:
                    rpc = json.loads(body)
                    if isinstance(rpc, dict) and isinstance(rpc.get("method"), str):
                        rpc_method = rpc["method"]
                        operation_started = time.perf_counter()
                    if rpc_method == "tools/call":
                        params = rpc.get("params", {}) or {}
                        if not isinstance(params, dict):
                            raise TypeError("tools/call params must be an object")
                        tool_name = params.get("name")
                        log_tool_name = _diagnostic_tool_name(tool_name)
                        raw_parameters = params.get("arguments", {})
                        parameters = raw_parameters if isinstance(raw_parameters, dict) else {}
                        capability = capability_for_tool(tool_name)
                        if tool_name == "control_fan" and isinstance(raw_parameters, dict):
                            from .fan.contracts import FanRequest, digest
                            try:
                                fan_request = FanRequest.model_validate(raw_parameters).checked()
                                telemetry.ordinary_fan_binding = digest(fan_request.model_dump())
                            except ValueError:
                                pass
                        if tool_name == "control_power" and isinstance(raw_parameters, dict):
                            from .power.contracts import PowerRequest, digest
                            try:
                                power_request = PowerRequest.model_validate(raw_parameters).checked()
                                telemetry.ordinary_power_binding = digest(power_request.model_dump())
                            except ValueError:
                                pass
                        if tool_name == "control_helper" and isinstance(raw_parameters, dict):
                            from .helper_value.contracts import HelperRequest, digest
                            try:
                                helper_request = HelperRequest.model_validate(raw_parameters).checked()
                                telemetry.ordinary_helper_value_binding = digest(helper_request.model_dump())
                            except ValueError:
                                pass
                        if tool_name == "control_device_configuration" and isinstance(raw_parameters, dict):
                            from .device_configuration.contracts import DeviceConfigurationRequest, digest
                            try:
                                device_configuration_request = DeviceConfigurationRequest.parse(raw_parameters)
                                telemetry.ordinary_device_configuration_binding = digest(
                                    device_configuration_request.model_dump())
                            except ValueError:
                                pass
                        telemetry.tool_name = tool_name
                        telemetry.tool_started = time.perf_counter()
                        METRICS.record_tool_call()
                except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                queue = list(chunks)

                async def replay():
                    return queue.pop(0) if queue else await receive()

                new_receive = replay

            if tool_name == "control_fan" and telemetry.ordinary_fan_binding is None:
                telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                failure = FailureResponse(
                    operation="control_fan", error="InvalidFanRequest",
                    error_code=telemetry.error_code, message="The fan request is invalid.",
                    retryable=False, request_id=request_id,
                )
                return await self._respond(
                    send, 400, failure.to_json(self.settings.response_size_limit).encode(),
                    request_id, b"application/json",
                )

            if tool_name == "control_power" and telemetry.ordinary_power_binding is None:
                telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                failure = FailureResponse(
                    operation="control_power", error="InvalidPowerRequest",
                    error_code=telemetry.error_code, message="The light/switch power request is invalid.",
                    retryable=False, request_id=request_id,
                )
                return await self._respond(
                    send, 400, failure.to_json(self.settings.response_size_limit).encode(),
                    request_id, b"application/json",
                )

            if tool_name == "control_helper" and telemetry.ordinary_helper_value_binding is None:
                telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                failure = FailureResponse(
                    operation="control_helper", error="InvalidHelperValueRequest",
                    error_code=telemetry.error_code,
                    message="The helper value request is invalid or not allowlisted.",
                    retryable=False, request_id=request_id,
                )
                return await self._respond(
                    send, 400, failure.to_json(self.settings.response_size_limit).encode(),
                    request_id, b"application/json",
                )

            if (tool_name == "control_device_configuration"
                    and telemetry.ordinary_device_configuration_binding is None):
                telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                failure = FailureResponse(
                    operation="control_device_configuration", error="InvalidDeviceConfigurationRequest",
                    error_code=telemetry.error_code,
                    message="The device-configuration request is invalid or not admitted.",
                    retryable=False, request_id=request_id,
                )
                return await self._respond(
                    send, 400, failure.to_json(self.settings.response_size_limit).encode(),
                    request_id, b"application/json",
                )

            forwarded = dict(scope)
            forwarded["path"] = path[len(self.prefix):] or "/"
            if forwarded["path"] in {"/mcp", "/mcp/"}:
                # The pinned MCP SDK (1.30.0) registers the configured
                # streamable route exactly.
                # Normalize both accepted external forms to that internal path
                # so Starlette never emits a client-visible slash redirect.
                forwarded["path"] = "/mcp"
            if forwarded.get("raw_path"):
                raw_prefix = self.prefix.encode()
                raw_path = forwarded["raw_path"]
                if raw_path.startswith(raw_prefix):
                    forwarded["raw_path"] = raw_path[len(raw_prefix):] or b"/"
                    if forwarded["raw_path"] in {b"/mcp", b"/mcp/"}:
                        forwarded["raw_path"] = b"/mcp"

            async def correlated_send(message):
                if message["type"] == "http.response.start":
                    telemetry.response_status = message["status"]
                    headers = list(message.get("headers", []))
                    headers.append((b"x-request-id", request_id.encode("ascii")))
                    message = {**message, "headers": headers}
                elif message["type"] == "http.response.body":
                    available = MAX_MCP_OUTCOME_CAPTURE_BYTES - len(response_capture)
                    if available > 0:
                        response_capture.extend(message.get("body", b"")[:available])
                await send(message)

            log_event(
                self.logger,
                logging.INFO,
                "request_started",
                "Authenticated MCP request started.",
                context={"tool": log_tool_name},
                secret=self.settings.access_secret,
            )
            if scope.get("method") == "POST" and request_oversized:
                parameters = {}
                telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                telemetry.result_status = "failure"
                telemetry.completeness = "failed"
                telemetry.response_status = 413
                definition = error_definition(ErrorCode.INVALID_REQUEST)
                failure = FailureResponse(
                    operation=tool_name or "mcp_request",
                    error="RequestTooLarge",
                    error_code=telemetry.error_code,
                    message=definition.message,
                    retryable=definition.retryable,
                    timing=Timing(total_ms=telemetry.total_duration_ms),
                    request_id=request_id,
                )
                await self._respond(
                    send,
                    413,
                    failure.to_json(self.settings.response_size_limit).encode(),
                    request_id,
                    b"application/json",
                )
                return
            if (
                rpc_method == "tools/call"
                and isinstance(rpc, dict)
                and not request_oversized
                and requires_prevalidation_enforcement(tool_name)
            ):
                rendered = await CANONICAL_DISPATCHER.enforce_prevalidation(
                    tool_name,
                    response_limit=self.settings.response_size_limit,
                )
                telemetry.response_status = 200
                await self._respond_mcp_tool_result(
                    send,
                    rpc_id=rpc.get("id"),
                    rendered=rendered,
                    request_id=request_id,
                )
                return
            if tool_name == "get_integration_inspection":
                from .integration_inspection.contracts import validate_arguments
                try:
                    validate_arguments(raw_parameters)
                except ValueError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation="get_integration_inspection", error="InvalidInspectionRequest",
                        error_code=telemetry.error_code, message="Invalid integration inspection arguments.",
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit), request_id=request_id,
                    )
                    return
            if tool_name == "get_backup_inventory":
                from .backup_inventory.contracts import validate_arguments as validate_backup_inventory
                try:
                    validate_backup_inventory(raw_parameters)
                except ValueError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation="get_backup_inventory", error="InvalidBackupInventoryRequest",
                        error_code=telemetry.error_code, message="Invalid backup inventory arguments.",
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit), request_id=request_id,
                    )
                    return
            # Equality, not set membership: tool_name is not yet known to be
            # hashable here (HAMCP-189 non-string names).
            if tool_name == "get_recorder_settings" or tool_name == "get_unregistered_entities" or tool_name == "get_configuration_definitions":
                if tool_name == "get_recorder_settings":
                    from .recorder_settings.contracts import validate_arguments as validate_hamcp132
                    error, message = "InvalidRecorderSettingsRequest", "Invalid recorder settings arguments."
                elif tool_name == "get_configuration_definitions":
                    from .configuration_definitions.contracts import validate_arguments as validate_hamcp132
                    error, message = "InvalidConfigurationDefinitionsRequest", "Invalid configuration definition arguments."
                else:
                    from .entity_reconciliation.contracts import validate_arguments as validate_hamcp132
                    error, message = "InvalidUnregisteredEntitiesRequest", "Invalid unregistered entity arguments."
                try:
                    validate_hamcp132(raw_parameters)
                except ValueError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation=tool_name, error=error,
                        error_code=telemetry.error_code, message=message,
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit), request_id=request_id,
                    )
                    return
            # Equality, not set membership (HAMCP-189 non-string names).
            if tool_name == "get_automation_run_counts":
                from .automation_runs.contracts import INVALID_MESSAGE, validate_arguments as validate_hamcp476
                try:
                    validate_hamcp476(raw_parameters)
                except ValueError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation=tool_name, error="InvalidAutomationRunCountsRequest",
                        error_code=telemetry.error_code, message=INVALID_MESSAGE,
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit), request_id=request_id,
                    )
                    return
            # Equality, not set membership (HAMCP-189 non-string names).
            if tool_name == "ha_search":
                # HAMCP-501 W6: refused before the Core lease and any read,
                # with the reply the tool itself gives.
                from .tools.search import refusal as native_search_refusal
                rendered = await native_search_refusal(raw_parameters)
                if rendered is not None:
                    telemetry.error_code = telemetry.error_code or ErrorCode.VALIDATION_FAILURE.value
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=rendered, request_id=request_id,
                    )
                    return
            # Equality, not set membership (HAMCP-189 non-string names).
            if tool_name == "capture_automation_baseline" or tool_name == "compare_automation_baselines":
                from .audit_baseline.capture_contracts import CaptureError
                from .tools.audit_baseline import validate_raw_arguments
                try:
                    validate_raw_arguments(tool_name, raw_parameters)
                except CaptureError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation=tool_name, error="InvalidBaselineRequest",
                        error_code=telemetry.error_code, message="Invalid automation baseline arguments.",
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit), request_id=request_id,
                    )
                    return
            # Equality, not set membership (HAMCP-189 non-string names).
            if (tool_name == "capture_automation_trace" or tool_name == "list_trace_snapshots"
                    or tool_name == "get_trace_snapshot" or tool_name == "set_automation_trace_watch"):
                from .tools.trace_snapshots import validate_raw_arguments
                from .trace_snapshots.contracts import TraceSnapshotError
                try:
                    validate_raw_arguments(tool_name, raw_parameters)
                except TraceSnapshotError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation=tool_name, error="InvalidTraceSnapshotRequest",
                        error_code=telemetry.error_code, message="Invalid trace snapshot arguments.",
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit),
                        request_id=request_id,
                    )
                    return
            if tool_name == "dashboard_integrity_analysis":
                from .dashboard_analysis.contracts import validate_arguments, AnalysisError
                try:
                    validate_arguments(raw_parameters)
                except AnalysisError:
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    failure = FailureResponse(
                        operation=tool_name, error="InvalidDashboardAnalysisRequest",
                        error_code=telemetry.error_code, message="Invalid dashboard analysis arguments.",
                        retryable=False, request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit),
                        request_id=request_id,
                    )
                    return
            # HAMCP-528: after each tool's own pre-validation above, so that
            # tool keeps its reply.
            if (
                rpc_method == "tools/call"
                and isinstance(rpc, dict)
                and isinstance(tool_name, str)
                and isinstance(raw_parameters, dict)
                and not _cursor_arguments_admitted(tool_name, raw_parameters)
            ):
                telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                failure = FailureResponse(
                    operation=tool_name, error="InvalidCursorRequest",
                    error_code=telemetry.error_code, message="Invalid cursor argument.",
                    retryable=False, request_id=request_id,
                    # Nothing was dispatched, as a raw-validating tool's own
                    # refusal states it.
                    metadata={"provider": "none", "fallback_occurred": False},
                )
                await self._respond_mcp_tool_result(
                    send, rpc_id=rpc.get("id"), rendered=failure.to_json(self.settings.response_size_limit),
                    request_id=request_id,
                )
                return
            core_route = (
                _gateway_core_route(tool_name, parameters, capability)
                if isinstance(tool_name, str)
                else None
            )
            if (
                self._core_runtime is not None
                and core_route is not None
                and core_route.classification == CORE_ROUTE_UNMAPPED
            ):
                # Core independence is never implied by a missing mapping.
                # Refuse before Core acquisition and before the application,
                # so no provider, upstream, or Home Assistant call occurs.
                # Production always installs the Core runtime; a gateway
                # composed without one enforces no Core gate at all.
                refusal_code = ErrorCode.UNSUPPORTED_OPERATION
                refusal_error = "CoreRequirementUnmapped"
                refusal_message = (
                    "The tool has no reviewed Core requirement mapping "
                    "and is refused."
                )
                if not capability and tool_name in reviewed_delegated_read_names():
                    # HAMCP-408 (HAAC-E051): a reviewed delegated read that is
                    # not currently published says so. The refusal point and
                    # the zero-dispatch guarantee are unchanged.
                    refusal_code = ErrorCode.PROVIDER_UNAVAILABLE
                    if delegated_tools_admitted():
                        refusal_error = "DelegatedToolNotAdmitted"
                        core_unmapped_reason = "delegated_tool_not_admitted"
                        refusal_message = (
                            "This delegated ha-mcp read is not admitted for the "
                            "current ha-mcp catalog and is refused."
                        )
                    else:
                        refusal_error = "UpstreamNotAdmitted"
                        core_unmapped_reason = "upstream_not_admitted"
                        refusal_message = (
                            "Delegated ha-mcp tools are not admitted, so this "
                            "delegated read is refused."
                        )
                definition = error_definition(refusal_code)
                telemetry.error_code = refusal_code.value
                telemetry.result_status = "failure"
                telemetry.completeness = "failed"
                telemetry.response_status = 200
                failure = FailureResponse(
                    operation=tool_name[:128],
                    error=refusal_error,
                    error_code=telemetry.error_code,
                    message=refusal_message,
                    details={
                        "reason": core_unmapped_reason,
                        "reason_code": core_unmapped_reason,
                        "core_authority_acquired": False,
                        "provider_dispatch_occurred": (
                            telemetry.provider_dispatch_count > 0
                        ),
                        "upstream_attempted": (
                            telemetry.ha_request_count > 0
                            or telemetry.upstream_request_count > 0
                        ),
                        "home_assistant_request_count": (
                            telemetry.ha_request_count
                        ),
                        "upstream_request_count": (
                            telemetry.upstream_request_count
                        ),
                    },
                    retryable=definition.retryable,
                    timing=Timing(total_ms=telemetry.total_duration_ms),
                    request_id=request_id,
                )
                core_unmapped_refused = True
                # An unmapped name is not a callable tool, so the result keeps
                # the client-visible isError=true that the MCP SDK gave an
                # unknown tool, with the structured refusal as its content.
                await self._respond_mcp_tool_result(
                    send,
                    rpc_id=rpc.get("id"),
                    rendered=failure.to_json(
                        self.settings.response_size_limit
                    ),
                    request_id=request_id,
                    is_error=True,
                )
                return
            core_requirements = (
                core_route.requirements if core_route is not None else ()
            )
            if self._core_runtime is not None and core_requirements:
                # HAMCP-165/155/232/145: an unadmitted runtime-only profile
                # is refused before the request is even validated; nothing is
                # read or stored and no Core authority is acquired.
                pending_admission = tool_name in PENDING_ADMISSION_TOOLS and bool(
                    self._pending_admission_details(tool_name, parameters)
                )
                try:
                    core_target = (
                        static_tool_target(tool_name, parameters)
                        if isinstance(tool_name, str) and not pending_admission
                        else None
                    )
                except StaticToolTargetRefused as refusal:
                    # No Core authority is acquired and the application is
                    # never invoked for a target that fails validation.
                    telemetry.error_code = ErrorCode.INVALID_REQUEST.value
                    telemetry.result_status = "failure"
                    telemetry.completeness = "failed"
                    telemetry.response_status = 200
                    failure = FailureResponse(
                        operation=tool_name,
                        error="InvalidStaticToolTarget",
                        error_code=telemetry.error_code,
                        message="The request does not name a valid exact target.",
                        details={
                            "reason": refusal.reason_code,
                            "reason_code": refusal.reason_code,
                            "field": refusal.field,
                            "plan_created": False,
                            "provider_dispatch_occurred": False,
                        },
                        retryable=False,
                        timing=Timing(
                            total_ms=telemetry.total_duration_ms
                        ),
                        request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send,
                        rpc_id=rpc.get("id"),
                        rendered=failure.to_json(
                            self.settings.response_size_limit
                        ),
                        request_id=request_id,
                    )
                    return
                if pending_admission:
                    core_authority = None
                elif core_target is None:
                    core_authority = self._core_runtime.acquire(
                        core_requirements
                    )
                else:
                    core_authority = self._core_runtime.acquire(
                        core_requirements, target=core_target
                    )
                if core_authority is None:
                    definition = error_definition(
                        ErrorCode.PROVIDER_UNAVAILABLE
                    )
                    telemetry.error_code = (
                        ErrorCode.PROVIDER_UNAVAILABLE.value
                    )
                    telemetry.result_status = "failure"
                    telemetry.completeness = "failed"
                    telemetry.response_status = 200
                    details = self._pending_admission_details(
                        tool_name, parameters
                    )
                    # HAMCP-498: a pending signed admission keeps precedence;
                    # otherwise an open Core restart window is retryable.
                    recovery = {} if details else self._core_recovery_details()
                    if not details and not recovery:
                        # HAMCP-514: any other Core unavailability names the
                        # unavailable provider and the Core capabilities the
                        # call needed. It stays non-retryable.
                        details = {
                            "provider": CORE_PROVIDER,
                            "core_capabilities": list(core_requirements),
                        }
                    failure = FailureResponse(
                        operation=tool_name,
                        error="CoreCapabilityUnavailable",
                        error_code=telemetry.error_code,
                        message=definition.message,
                        details=details or recovery,
                        retryable=bool(recovery) or definition.retryable,
                        timing=Timing(
                            total_ms=telemetry.total_duration_ms
                        ),
                        request_id=request_id,
                    )
                    await self._respond_mcp_tool_result(
                        send,
                        rpc_id=rpc.get("id"),
                        rendered=failure.to_json(
                            self.settings.response_size_limit
                        ),
                        request_id=request_id,
                    )
                    return

                def authorize_core_dispatch() -> bool:
                    nonlocal core_commits
                    if core_commits is not None:
                        return self._core_runtime.revalidate(
                            core_authority,
                            core_commits,
                        )
                    core_commits = self._core_runtime.consume(core_authority)
                    return core_commits is not None

                # The gateway authenticates and acquires authority, but the
                # provider client commits it only immediately before the first
                # provider interaction and revalidates that active commit before
                # every later interaction in the same request. A retired Core
                # generation therefore cannot authorize a second provider call.
                telemetry.core_dispatch_authorizer = authorize_core_dispatch
            await self.app(forwarded, new_receive, correlated_send)
            # Classify every tools/call response, whatever its name value: a
            # falsey malformed name is refused by the SDK and still owes one
            # bounded generic audit record and one error count.
            if rpc_method == "tools/call" and response_capture:
                self._apply_mcp_outcome(telemetry, bytes(response_capture))
        except Exception:
            telemetry.error_code = telemetry.error_code or ErrorCode.INTERNAL_SERVER_ERROR.value
            if rpc_method != "tools/call":
                METRICS.record_error(telemetry.error_code)
            log_event(
                self.logger,
                logging.ERROR,
                "request_failed",
                "MCP request failed.",
                context={"error_code": telemetry.error_code, "tool": log_tool_name},
                secret=self.settings.access_secret,
                exc_info=True,
            )
            raise
        finally:
            telemetry.ordinary_fan_binding = None
            telemetry.ordinary_power_binding = None
            telemetry.ordinary_helper_value_binding = None
            telemetry.ordinary_device_configuration_binding = None
            if core_authority is not None:
                # A task that escaped the request lifetime must not inherit a
                # callback that can authorize another provider interaction.
                telemetry.core_dispatch_authorizer = lambda: False
            if self._core_runtime is not None:
                if core_commits is not None:
                    self._core_runtime.finish(core_commits)
                elif core_authority is not None:
                    self._core_runtime.release(core_authority)
            # recent_error_counts measures terminal public tool outcomes. The
            # transport, provider, and response-conversion layers may all see
            # the same exception, but one tools/call contributes one count.
            # Any tools/call is a terminal tool outcome, including an empty name
            # refused as unmapped and a malformed name refused by the SDK.
            if rpc_method == "tools/call" and telemetry.error_code:
                METRICS.record_error(telemetry.error_code)
            if telemetry.tool_started is not None:
                telemetry.tool_duration_ms = round(
                    (time.perf_counter() - telemetry.tool_started) * 1000, 3
                )
                METRICS.record_tool_completion(telemetry.tool_duration_ms)
            transport_duration = telemetry.total_duration_ms
            operation_duration = (
                round((time.perf_counter() - operation_started) * 1000, 3)
                if operation_started is not None
                else None
            )
            METRICS.record_transport_completion()
            if operation_duration is not None and rpc_method is not None:
                METRICS.record_mcp_operation(operation_duration, rpc_method)
            # Only a string name has a tool audit shape.  A non-string name
            # (rejected by the SDK) falls to the generic request record, and
            # an empty name refused as unmapped keeps the refusal record.
            if isinstance(tool_name, str) and (
                tool_name or core_unmapped_refused
            ):
                risk = capability.get("risk")
                access = (
                    "proposal"
                    if capability.get("operation_class") == "proposal"
                    else "write"
                    if risk
                    in {
                        "behavioral_write",
                        "physical_action",
                        "destructive",
                        "infrastructure",
                        "infrastructure_write",
                        "engineering_evidence_write",
                        "high_risk_infrastructure_action",
                    }
                    else "read"
                )
                # HAMCP-540: with no reviewed shape below, a row holds argument
                # names and bounded identifiers, never another value.
                advertised = _advertised_arguments(tool_name)
                argument_fields = _audit_argument_fields(parameters, advertised)
                identifiers, identifiers_withheld = _audit_identifiers(
                    parameters, advertised, self._known_secrets
                )
                resource_ids = identifiers
                audit_parameters = argument_fields
                # The two refusal shapes below hold field names only.
                value_free_audit = core_unmapped_refused
                if core_unmapped_refused:
                    # The name has no reviewed audit shape and its arguments
                    # are untrusted.  Retain only bounded field names and the
                    # refusal fact.
                    audit_parameters = {
                        "core_route": "unmapped",
                        "reason_code": core_unmapped_reason,
                        **argument_fields,
                        "provider_dispatch_occurred": False,
                        "upstream_attempted": False,
                    }
                    resource_ids = {}
                elif tool_name not in {"get_integration_inspection", "get_backup_inventory", "get_recorder_settings", "get_unregistered_entities", "get_configuration_definitions", "get_incident_logs", "get_history_slices", "get_automation_run_counts", "ha_search", "capture_automation_baseline", "compare_automation_baselines", "dashboard_integrity_analysis", "ha_get_app", "create_addon_restart_plan", *TRACE_SNAPSHOT_TOOLS} and telemetry.error_code in {
                    ErrorCode.INVALID_REQUEST.value,
                    ErrorCode.VALIDATION_FAILURE.value,
                }:
                    # Invalid caller values are untrusted.  Preserve only the
                    # bounded field names needed to diagnose a schema failure.
                    value_free_audit = True
                    audit_parameters = {
                        "validation": "rejected",
                        **argument_fields,
                    }
                    if tool_name == "reverify_configuration_task":
                        # Unknown field names are caller content too. Only the
                        # fixed public schema names may enter this tool's audit.
                        allowed = {"task_id", "expected_plan_hash", "request_id"}
                        audit_parameters = {
                            "validation": "rejected",
                            "argument_fields": sorted(allowed.intersection(parameters)),
                            "unknown_fields_present": any(key not in allowed for key in parameters),
                        }
                    if tool_name == "get_dashboard_config":
                        # HAMCP-594 (Q-E, Q-E2): a refused read still records
                        # the dashboard and slice it asked for, through the
                        # provider's checks; a rejected value is None and
                        # never copied.
                        audit_parameters["url_path"] = _dashboard_refusal_url_path(
                            parameters.get("url_path")
                        )
                        selection = _dashboard_config_audit_parameters(parameters)
                        audit_parameters["view"] = selection["view"]
                        audit_parameters["card_path"] = selection["card_path"]
                    if (
                        capability.get("category")
                        == "upstream_read_gateway"
                    ):
                        audit_parameters.update(
                            _delegated_audit_attribution(telemetry)
                        )
                    resource_ids = {}
                elif tool_name == "upsert_automation":
                    # Preserve only the bounded target and fail-closed reason;
                    # the caller-supplied configuration is never audited.
                    audit_parameters = {
                        "automation_id": identifiers.get("automation_id", ""),
                        "refusal_reason": "governance_required",
                    }
                elif tool_name == "delete_automation":
                    audit_parameters = {
                        "automation_id": identifiers.get("automation_id", ""),
                        "refusal_reason": "operation_prohibited",
                    }
                elif tool_name in {"call_service", "reload_domain"}:
                    audit_parameters = {
                        "refusal_reason": "provider_unavailable",
                    }
                elif capability.get("category") == "governance":
                    audit_parameters = _audit_allowlisted(
                        parameters,
                        (
                            "plan_id",
                            "automation_id",
                            "addon_slug",
                            "operation",
                            "expiration_minutes",
                        ),
                        advertised,
                        identifiers,
                    )
                    if "unknown_fields_present" in argument_fields:
                        audit_parameters["unknown_fields_present"] = True
                elif tool_name == "change_impact_analysis":
                    # Cursor material and result evidence never enter audit.
                    # Keep only bounded validated intent plus aggregate output.
                    audit_parameters = _audit_allowlisted(
                        parameters,
                        (
                            "entity_id",
                            "replacement_entity_id",
                            "operation",
                            "include_indirect",
                            "max_depth",
                            "source_types",
                            "detail_level",
                            "limit",
                            "refresh_index",
                        ),
                        advertised,
                        identifiers,
                    )
                elif tool_name == "configuration_integrity_analysis":
                    audit_parameters = _integrity_audit_parameters(parameters)
                elif tool_name == "incident_correlation":
                    # Record bounded intent and counts, never raw cursors or
                    # entity lists, evidence, traces, history, or log text.
                    audit_parameters = {
                        key: parameters[key]
                        for key in (
                            "lookback_hours",
                            "correlation_window_minutes",
                            "trace_limit",
                            "include_dependency_context",
                            "include_integrity_context",
                            "include_reliability_context",
                            "detail_level",
                            "limit",
                            "refresh_index",
                        )
                        if key in parameters
                    }
                    audit_parameters.update(
                        {
                            "focus_entity_supplied": bool(parameters.get("focus_entity_id")),
                            "automation_id_supplied": bool(parameters.get("automation_id")),
                            "related_entity_count": len(parameters.get("related_entity_ids") or [])
                            if isinstance(parameters.get("related_entity_ids"), list)
                            else 0,
                            "cursor_present": bool(parameters.get("cursor")),
                        }
                    )
                elif tool_name == "handoff_generation":
                    # Handoff source objects, Markdown, evidence and raw cursor
                    # are excluded. Retain only bounded validated intent.
                    audit_parameters = {
                        key: parameters[key]
                        for key in (
                            "handoff_type", "lookback_hours",
                            "include_runtime_health", "include_governance_context",
                            "include_dependency_context", "include_integrity_context",
                            "include_reliability_context", "include_incident_context",
                            "include_recommendations", "detail_level", "output_format",
                            "limit", "refresh_index",
                        )
                        if key in parameters
                    }
                    audit_parameters.update({
                        "focus_entity_count": len(parameters.get("focus_entity_ids") or []) if isinstance(parameters.get("focus_entity_ids"), list) else 0,
                        "automation_count": len(parameters.get("automation_ids") or []) if isinstance(parameters.get("automation_ids"), list) else 0,
                        "change_plan_count": len(parameters.get("change_plan_ids") or []) if isinstance(parameters.get("change_plan_ids"), list) else 0,
                        "cursor_present": bool(parameters.get("cursor")),
                    })
                elif tool_name == "list_dashboards":
                    audit_parameters = {
                        "limit": parameters.get("limit", 100),
                        "cursor_present": bool(parameters.get("cursor")),
                        "provider": "direct_ha_api",
                    }
                elif tool_name == "get_dashboard_config":
                    audit_parameters = _dashboard_config_audit_parameters(parameters)
                elif tool_name == "dashboard_integrity_analysis":
                    audit_parameters = {
                        "model": "dashboard-integrity-v1",
                        "limit": parameters.get("limit", 25) if type(parameters.get("limit", 25)) is int and 1 <= parameters.get("limit", 25) <= 100 else None,
                        "cursor_present": bool(parameters.get("cursor")),
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_audit_log":
                    # HAMCP-475: cursor material never enters audit.
                    audit_parameters = {
                        key: parameters[key]
                        for key in ("lines", "event")
                        if key in parameters
                    }
                    audit_parameters["cursor_present"] = bool(parameters.get("cursor"))
                    # HAMCP-518: the summary flag as a bool, or None for any
                    # other value; the value itself never enters audit.
                    summary_flag = parameters.get("summary", False)
                    audit_parameters["summary"] = summary_flag if type(summary_flag) is bool else None
                    # HAMCP-615: the export flag the same way, kept only when
                    # the caller sent it so other calls audit as before.
                    if "export" in parameters:
                        export_flag = parameters["export"]
                        audit_parameters["export"] = export_flag if type(export_flag) is bool else None
                elif tool_name in ("get_automation_trace", "get_script_trace"):
                    # HAMCP-446: the summary cursor never enters audit (as
                    # HAMCP-475); the view is kept only when it is a view.
                    audit_parameters = dict(argument_fields)
                    if "view" in parameters:
                        view = parameters["view"]
                        audit_parameters["view"] = view if trace_path_summary.is_view(view) else None
                    if "cursor" in parameters:
                        audit_parameters["cursor_present"] = bool(parameters["cursor"])
                elif tool_name in TRACE_SNAPSHOT_TOOLS:
                    # HAMCP-225: pattern-checked identifiers and bounded flags
                    # only; note text, cursors and rejected values are never
                    # copied into the audit.
                    audit_parameters = _trace_snapshot_audit_parameters(
                        tool_name, parameters, self._known_secrets)
                    resource_ids = {}
                elif tool_name == "capture_automation_baseline":
                    audit_parameters = {
                        "scope": "loaded_automation_entities-v1",
                        "limit": parameters.get("limit", 25) if type(parameters.get("limit", 25)) is int and 1 <= parameters.get("limit", 25) <= 100 else None,
                        "cursor_present": bool(parameters.get("cursor")),
                        "resume_present": bool(parameters.get("resume_capture_id")),
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "compare_automation_baselines":
                    # HAMCP-228: presence and counts only; no capture id,
                    # configuration id or fingerprint value is copied.
                    fingerprints = parameters.get("recorded_fingerprints")
                    audit_parameters = {
                        "model": "automation-baseline-compare-v1",
                        "later_capture_present": bool(parameters.get("later_capture_id")),
                        "recorded_fingerprint_count": len(fingerprints) if type(fingerprints) is list and len(fingerprints) <= 1000 else None,
                        "fingerprint_model_present": bool(parameters.get("fingerprint_model")),
                        "cursor_present": bool(parameters.get("cursor")),
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_integration_inspection":
                    # All argument/resource values and cursor material are
                    # excluded, including malformed input and rejected keys.
                    audit_parameters = {
                        "integration": "alarmo", "profile": "alarmo-configuration-read-v1",
                        "limit": parameters.get("limit", 25) if type(parameters.get("limit", 25)) is int and 1 <= parameters.get("limit", 25) <= 50 else None,
                        "cursor_present": bool(parameters.get("cursor")),
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_backup_inventory":
                    # Only the bounded limit is retained; rejected keys and
                    # malformed values are never copied into the audit.
                    audit_parameters = {
                        "profile": "backup-inventory-read-v1",
                        "limit": parameters.get("limit", 25) if type(parameters.get("limit", 25)) is int and 1 <= parameters.get("limit", 25) <= 50 else None,
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_recorder_settings":
                    # Only a bounded count is retained; entity IDs, rejected
                    # keys and malformed values are never copied into the audit.
                    entity_ids = parameters.get("entity_ids", [])
                    audit_parameters = {
                        "profile": "recorder-settings-read-v1",
                        "entity_count": len(entity_ids) if type(entity_ids) is list and len(entity_ids) <= 50 else None,
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_unregistered_entities":
                    domains = parameters.get("domains")
                    limit = parameters.get("limit", 200)
                    audit_parameters = {
                        "profile": "unregistered-entities-read-v1",
                        "domain_count": len(domains) if type(domains) is list and len(domains) <= 50 else None,
                        "limit": limit if type(limit) is int and 1 <= limit <= 500 else None,
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_configuration_definitions":
                    # Only bounded counts are retained; entity IDs, integration
                    # names and rejected values are never copied into the audit.
                    entity_ids = parameters.get("entity_ids", [])
                    integrations = parameters.get("integrations", [])
                    audit_parameters = {
                        "profile": "configuration-definitions-read-v1",
                        "entity_count": len(entity_ids) if type(entity_ids) is list and len(entity_ids) <= 50 else None,
                        "integration_count": len(integrations) if type(integrations) is list and len(integrations) <= 12 else None,
                        "provider": "engineering", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_incident_logs":
                    # HAMCP-131: only validated source keys and bounded values;
                    # the text filter, times and cursor are never copied.
                    from .incident_logs.contracts import validate_arguments as validate_hamcp131
                    try:
                        checked = validate_hamcp131(parameters)
                    except ValueError:
                        checked = None
                    audit_parameters = {
                        "profile": "incident-window-journal-read-v1",
                        "sources": list(checked["sources"]) if checked else None,
                        "min_level": checked["min_level"] if checked else None,
                        "limit": checked["limit"] if checked else None,
                        "text_filter_present": bool(checked and checked["text"] is not None),
                        "cursor_present": bool(checked and checked["cursor"] is not None),
                        "provider": "supervisor_incident_logs", "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_history_slices":
                    # HAMCP-131: the entity domain and bounded values only;
                    # the entity ID, times and cursor are never copied.
                    from .history_slices.contracts import validate_arguments as validate_hamcp131_history
                    try:
                        checked = validate_hamcp131_history(parameters)
                    except ValueError:
                        checked = None
                    audit_parameters = {
                        "profile": "history-slices-read-v1",
                        "entity_domain": checked["entity_id"].split(".", 1)[0] if checked else None,
                        "limit": checked["limit"] if checked else None,
                        "end_defaulted": bool(checked and checked["end_defaulted"]),
                        "cursor_present": bool(checked and checked["cursor"] is not None),
                        "provider": "engineering", "data_providers": ["direct_ha_api"],
                        "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "get_automation_run_counts":
                    # HAMCP-476: the mode and bounded shape only; automation
                    # IDs and window times are never copied.
                    from .automation_runs.contracts import validate_arguments as validate_hamcp476_audit
                    try:
                        checked = validate_hamcp476_audit(parameters)
                    except ValueError:
                        checked = None
                    audit_parameters = {
                        "profile": "automation-run-counts-read-v1",
                        "mode": checked["mode"] if checked else None,
                        "automation_id_count": (len(checked["automation_ids"])
                                                if checked and checked["automation_ids"] else None),
                        "window_kind": checked["window_kind"] if checked else None,
                        "end_time_present": bool(checked and checked["end_time"] is not None),
                        "provider": "engineering", "data_providers": ["direct_ha_api"],
                        "fallback": "none",
                    }
                    resource_ids = {}
                elif tool_name == "ha_search":
                    # HAMCP-501 W6: closed names, booleans, counts and buckets
                    # only; the query, filter and field texts are never copied.
                    from .tools.search import audit_parameters as native_search_audit
                    audit_parameters = native_search_audit(parameters)
                    resource_ids = {}
                elif tool_name == "ha_config_get_yaml":
                    # HAMCP-642: the validated path only; a refused value and
                    # a path holding a configured secret are never copied.
                    from .tools.yaml_config import audit_parameters as native_yaml_audit
                    audit_parameters = native_yaml_audit(parameters, self._known_secrets)
                    resource_ids = {}
                elif tool_name == "ha_get_skill_guide":
                    # HAMCP-640 (D28): shipped skill and file names only; a
                    # name outside the shipped set is never copied.
                    from .tools.skill_guide import audit_parameters as native_skill_audit
                    audit_parameters = native_skill_audit(parameters)
                    resource_ids = {}
                elif tool_name == "ha_get_app":
                    # HAMCP-809 (#793 r1 H1, D122b): validated values only; a
                    # refused call records known field names and whether an
                    # unknown one was present, never the unknown key itself.
                    from .tools.addons import audit_parameters as native_addons_audit
                    audit_parameters = native_addons_audit(parameters)
                    resource_ids = {}
                elif tool_name == "create_addon_restart_plan":
                    # HAMCP-860 (A2.2): one closed row for a success and for
                    # every refusal; the slug stays in resource_ids, by the
                    # shared identifier rule.
                    from .tools.governance import (
                        addon_restart_audit_parameters,
                    )
                    audit_parameters = addon_restart_audit_parameters(
                        parameters, telemetry.audit_context
                    )
                elif capability.get("category") == "upstream_read_gateway":
                    # Generic reads may carry search text, templates, or other
                    # untrusted content.  Audit only the reviewed route,
                    # bounded field names, and already-bounded *_id resources.
                    audit_parameters = {
                        **argument_fields,
                        **_delegated_audit_attribution(telemetry),
                    }
                if not value_free_audit:
                    # HAMCP-528: one rule for every cursor tool and shape.
                    audit_parameters = _cursor_audit_parameters(
                        tool_name, parameters, audit_parameters)
                if identifiers_withheld and resource_ids is identifiers:
                    # A shape that records no identifier needs no such flag.
                    audit_parameters["identifiers_withheld"] = True
                self.audit.write(AuditRecord(
                    request_id=request_id,
                    tool_name=tool_name,
                    capability_classification=capability.get("status"),
                    operation_category=capability.get("category"),
                    access=access,
                    authenticated=True,
                    caller_id=caller_id,
                    session_label=telemetry.session_label,
                    parameters=audit_parameters,
                    result_status=(
                        telemetry.result_status
                        if telemetry.result_status
                        else
                        "failure"
                        if telemetry.error_code
                        else "success" if (telemetry.response_status or 500) < 400 else "failure"
                    ),
                    error_code=telemetry.error_code,
                    duration_ms=telemetry.tool_duration_ms or operation_duration,
                    ha_endpoint_categories=sorted(telemetry.endpoint_categories),
                    resource_ids=resource_ids,
                    analysis_summary=(
                        _fan_request_summary(telemetry)
                        if tool_name == "control_fan"
                        else _power_request_summary(telemetry)
                        if tool_name == "control_power"
                        else _helper_value_request_summary(telemetry)
                        if tool_name == "control_helper"
                        else _device_configuration_request_summary(telemetry)
                        if tool_name == "control_device_configuration"
                        else
                        {
                            **dict(telemetry.audit_context),
                            **(
                                {
                                    "operation_class": (
                                        capability.get(
                                            "operation_class"
                                        )
                                    )
                                }
                                if capability.get("operation_class")
                                else {}
                            ),
                        }
                        if tool_name in {
                            "change_impact_analysis",
                            "configuration_integrity_analysis",
                            "incident_correlation",
                            "handoff_generation",
                            "get_core_log_history",
                            "get_incident_logs",
                            "get_history_slices",
                            "get_automation_run_counts",
                            "ha_search",
                            "get_integration_inspection",
                            "get_backup_inventory",
                            "get_recorder_settings",
                            "get_unregistered_entities",
                            "get_configuration_definitions",
                            "capture_automation_baseline",
                            "compare_automation_baselines",
                            "dashboard_integrity_analysis",
                            "get_security_metadata",
                            "ha_get_app",
                            *TRACE_SNAPSHOT_TOOLS,
                        }
                        else {
                            "operation_class": (
                                capability.get("operation_class")
                            ),
                            **(
                                {"outcome_class": "domain_outcome"}
                                if telemetry.error_code
                                == ErrorCode.ADDON_NOT_FOUND.value
                                else {}
                            ),
                        }
                        if capability.get("operation_class")
                        else {}
                    ),
                ), registry=telemetry.sanitizer_registry)
            elif authenticated_request_accepted and telemetry.error_code:
                self.audit.write(
                    {
                        "event": "mcp_request",
                        "request_id": request_id,
                        "authenticated": True,
                        "caller_id": caller_id,
                        **_session_label_audit(telemetry.session_label),
                        "mcp_method": rpc_method or "invalid",
                        "result_status": "failure",
                        "error_code": telemetry.error_code,
                    }
                )
            log_event(
                self.logger,
                logging.INFO,
                "request_completed",
                "MCP request completed.",
                context={
                    "tool": log_tool_name,
                    "mcp_method": rpc_method,
                    "operation_duration_ms": operation_duration,
                    "tool_duration_ms": telemetry.tool_duration_ms,
                    "transport_duration_ms": transport_duration,
                    "response_status": telemetry.response_status,
                    "error_code": telemetry.error_code,
                    "completeness": telemetry.completeness,
                },
                secret=self.settings.access_secret,
            )
            end_request(context_token)


def resolve_client_address(
    scope,
    *,
    trust_cf_connecting_ip: bool,
    trusted_proxy_networks: tuple,
) -> str:
    """Return a bounded canonical client identity from a trusted network path."""

    client = scope.get("client")
    direct = _canonical_ip(client[0] if client else None)
    if direct is None:
        return UNKNOWN_CLIENT_IDENTITY
    if not trust_cf_connecting_ip:
        return direct
    direct_address = ipaddress.ip_address(direct)
    if not any(direct_address in network for network in trusted_proxy_networks):
        return direct
    forwarded = AuthenticatedMcpGateway._header(scope, b"cf-connecting-ip")
    return _canonical_ip(forwarded) or direct


def _canonical_ip(value) -> str | None:
    try:
        return ipaddress.ip_address(str(value).strip()).compressed
    except (ValueError, TypeError):
        return None
