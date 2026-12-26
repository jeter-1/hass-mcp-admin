"""Beta application composition, validation, and structured startup."""

import asyncio
import base64
from contextlib import contextmanager
import functools
import logging
import os
import sys
import ipaddress
import time
from urllib.parse import parse_qsl, unquote, urlsplit

from starlette.responses import HTMLResponse
import uvicorn

from .approval_identity import AdministratorVerifier
from .approval_web import _page as approval_page
from .approval_web import create_approval_application as create_ingress_web_application
from .audit import AuditLogger
from .bulk_executor import BULK_EXECUTOR, run_bulk
from .fan.service import FAN_OPERATIONS
from .power.service import POWER_OPERATIONS
from .helper_value.service import HELPER_VALUE_OPERATIONS
from .device_configuration.service import DEVICE_CONFIGURATION_OPERATIONS
from .configuration import (
    MAX_TRUSTED_PROXY_CIDRS,
    MIN_ACCESS_SECRET_LENGTH,
    RouteOnlySecretPathError,
    SeparatorOnlySecretPathError,
    Settings,
    load_settings,
    parse_upstream_dashboard_endpoint,
)
from .errors import ConfigurationError, GovernanceError
from . import secret_paths
from . import secret_set
from .logging_config import (
    configure_logging,
    get_logger,
    log_event,
    uvicorn_log_config,
)
from .health import HEALTH
from .clients import HomeAssistantRestClient
from .clients import HomeAssistantWebSocketClient
from .clients.websocket import HeldWebSocketSession
from .governance import GOVERNANCE
from .governance.approval_notifications import validate_notification_service
from .governance.runtime import STORAGE_REFUSAL_NEXT_STEP, storage_refusal_code
from .governance.validation import SENSITIVE_KEYS
from .dependency import DEPENDENCY_ANALYSIS
from .reliability import RELIABILITY_ANALYSIS
from .impact import CHANGE_IMPACT_ANALYSIS
from .integrity import CONFIGURATION_INTEGRITY_ANALYSIS
from .incident import INCIDENT_CORRELATION
from .handoff import HANDOFF_GENERATION
from .routing import AuthenticatedMcpGateway
from .providers.core_dashboard import (
    CORE_DASHBOARD,
    CoreDashboardSaver,
    GovernedDashboardProvider,
)
from .providers.upstream_dashboard import UPSTREAM_DASHBOARD
from .providers.upstream_read_gateway import UPSTREAM_READ_GATEWAY
from .providers.operational_lifecycle import (
    UPSTREAM_OPERATIONAL_LIFECYCLE,
)
from .providers.upstream_registry import RegistryValidationError, UpstreamTrustRegistry
from .ha_mcp_readmission.registry import TRUST_ANCHOR_KEY_ID
from .ha_core_readmission.runtime import CORE_READMISSION
from .trace_snapshots.runtime import TRACE_SNAPSHOTS
from .signed_registry import (
    RegistryValidationError as SignedRegistryValidationError,
    TrustAnchorStore,
)
from .tools import get_registered_server
from .tools import script_config
from .inbound_topology_observer import create_mcp_listener, finish_mcp_observation
from .inbound_security import compile_policy

VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
# HAMCP-350: the longest the authenticated MCP endpoint waits, after the MCP
# listener starts, for the first ha-mcp reconcile. 20 s covers the fifth
# transient attempt (backoff 1, 2, 4, 8 s lands it at about 15 s).
INITIAL_RECONCILIATION_READINESS_DEADLINE_SECONDS = 20.0
STARTUP_PHASE_EVENT = "startup_phase_timing"


def _direct_controls() -> tuple:
    return (
        FAN_OPERATIONS,
        POWER_OPERATIONS,
        HELPER_VALUE_OPERATIONS,
        DEVICE_CONFIGURATION_OPERATIONS,
    )


def validate_settings(settings: Settings) -> None:
    errors = []
    try:
        compile_policy(settings.mcp_allowed_hosts, settings.mcp_allowed_origins, settings.port)
    except ValueError:
        errors.append("invalid_mcp_inbound_policy")
    if not settings.ha_token:
        errors.append("Home Assistant API token is unavailable")
    if not settings.ha_url.startswith(("http://", "https://")):
        errors.append("Home Assistant URL must use http or https")
    if not settings.access_secret or len(settings.access_secret) < MIN_ACCESS_SECRET_LENGTH:
        errors.append(
            f"access_secret is unset or shorter than {MIN_ACCESS_SECRET_LENGTH} characters"
        )
    elif settings.access_secret.isdigit():
        errors.append("access_secret must not consist only of digits")
    if not 1 <= settings.port <= 65535:
        errors.append("port must be between 1 and 65535")
    if not 1 <= settings.ingress_port <= 65535:
        errors.append("ingress_port must be between 1 and 65535")
    if settings.ingress_port == settings.port:
        errors.append("ingress_port must be separate from the MCP port")
    if not validate_notification_service(settings.approval_notification_service):
        errors.append(
            "approval_notification_service must be empty or match "
            "notify.mobile_app_<device>"
        )
    if settings.audit_enabled and not settings.audit_path.strip():
        errors.append("audit output path is required when auditing is enabled")
    if settings.audit_max_payload_chars < 512:
        errors.append("audit_max_payload_chars must be at least 512")
    if settings.log_level not in VALID_LOG_LEVELS:
        errors.append("log_level must be DEBUG, INFO, WARNING, or ERROR")
    if not 0 < settings.ha_timeout_seconds <= 300:
        errors.append("ha_timeout_seconds must be greater than 0 and at most 300")
    if not 1024 <= settings.response_size_limit <= 1_000_000:
        errors.append("response_size_limit must be between 1024 and 1000000")
    if settings.prewarm_startup_delay_seconds < 0:
        errors.append("prewarm_startup_delay_seconds must not be negative")
    if settings.prewarm_retry_delay_seconds < 300:
        errors.append("prewarm_retry_delay_seconds must be at least 300")
    if settings.dependency_index_soft_ttl_seconds <= 0:
        errors.append("dependency_index_soft_ttl_seconds must be positive")
    if (
        settings.dependency_index_hard_ttl_seconds
        <= settings.dependency_index_soft_ttl_seconds
    ):
        errors.append(
            "dependency_index_hard_ttl_seconds must be greater than dependency_index_soft_ttl_seconds"
        )
    if not settings.redaction_enabled:
        errors.append("redaction_enabled must remain true")
    if not settings.governance_path.strip():
        errors.append("governance_path is required")
    if not 1 <= settings.governance_retention_days <= 365:
        errors.append("governance_retention_days must be between 1 and 365")
    if len(settings.trusted_proxy_cidrs) > MAX_TRUSTED_PROXY_CIDRS:
        errors.append(
            f"trusted_proxy_cidrs must contain at most {MAX_TRUSTED_PROXY_CIDRS} entries"
        )
    for value in settings.trusted_proxy_cidrs:
        try:
            ipaddress.ip_network(value, strict=False)
        except ValueError:
            errors.append("trusted_proxy_cidrs contains an invalid IP address or CIDR")
    try:
        parse_upstream_dashboard_endpoint(settings.upstream_dashboard_mcp_url)
    except (SeparatorOnlySecretPathError, RouteOnlySecretPathError) as exc:
        # HAMCP-288 round 4: the specific reason; it names the option and
        # carries no part of the value.
        errors.append(str(exc))
    except ValueError:
        errors.append(
            "upstream_dashboard_mcp_url is malformed or lacks a secret-bearing credential"
        )
    if settings.upstream_trust_registry_enabled:
        try:
            UpstreamTrustRegistry(
                enabled=True,
                public_key=settings.upstream_trust_registry_public_key,
            )
        except RegistryValidationError:
            errors.append(
                "upstream_trust_registry_public_key must be a base64 Ed25519 public key when the registry is enabled"
            )
    if settings.ha_mcp_release_registry_enabled:
        try:
            TrustAnchorStore.from_base64(
                {
                    TRUST_ANCHOR_KEY_ID: (
                        settings.ha_mcp_release_registry_public_key
                    )
                }
            )
        except SignedRegistryValidationError:
            errors.append(
                "ha_mcp_release_registry_public_key must be a base64 Ed25519 public key when the registry is enabled"
            )
    if settings.ha_core_release_registry_enabled:
        from .ha_core_readmission.registry_models import CORE_REGISTRY_KEY_ID

        try:
            TrustAnchorStore.from_base64(
                {CORE_REGISTRY_KEY_ID: settings.ha_core_release_registry_public_key}
            )
            core_key = base64.b64decode(settings.ha_core_release_registry_public_key)
            for existing in (
                settings.ha_mcp_release_registry_public_key,
                settings.upstream_trust_registry_public_key,
            ):
                try:
                    shared_key = bool(existing) and base64.b64decode(existing, validate=True) == core_key
                except ValueError:
                    shared_key = False
                if shared_key:
                    errors.append("Core release registry requires an independent signing identity")
                    break
        except SignedRegistryValidationError:
            errors.append(
                "ha_core_release_registry_public_key must be a base64 Ed25519 public key when the registry is enabled"
            )
    if errors:
        raise ConfigurationError(
            "Beta configuration validation failed.", details={"issues": errors}
        )


def configure_secret_set(settings: Settings) -> None:
    """HAMCP-726: install the known-secret set every screen reads.

    The access secret, the Core token and the endpoint's credential parts:
    the fragments ``secret_paths`` matches (configured first), never an entry
    equal to a query key name or a credential key word (``password``,
    ``token``): as a known secret a word would be replaced before the rule
    that reads ``password=`` sees it. The endpoint entries that hold no
    credential part of any length (the host) are the set's public entries.
    """

    url = (settings.upstream_dashboard_mcp_url or "").strip()
    keys: set[str] = set()
    parts: set[str] = set()
    public: tuple[str, ...] = ()
    if url:
        try:
            parsed = urlsplit(url)
            query = parse_qsl(parsed.query, keep_blank_values=True)
            keys = {key for key, _item in query}
            raw = [parsed.username, parsed.password, *(item for _key, item in query)]
            parts = {form for item in raw if item for form in (item, unquote(item))}
            endpoint = parse_upstream_dashboard_endpoint(url)
        except ValueError:
            endpoint = None
        if endpoint is not None:
            public = tuple(entry for entry in endpoint.secret_values
                           if not any(part in entry for part in (*parts, *secret_paths.fragments())))
    words = {word.casefold() for word in (*keys, *SENSITIVE_KEYS)}
    credentials = tuple(item for item in secret_paths.fragments() if item.casefold() not in words)
    secret_set.configure((settings.access_secret, settings.ha_token, *credentials), public=public)


def create_application(
    settings: Settings | None = None,
    *,
    core_snapshot_source=None,
):
    settings = settings or load_settings()
    # HAMCP-288: the configured ha-mcp secret path is redacted from every
    # output before any provider, sink or listener exists.
    secret_paths.configure(settings.upstream_dashboard_mcp_url)
    configure_secret_set(settings)
    from .audit_baseline.capture_runtime import AUTOMATION_BASELINE_CAPTURE
    from .integration_inspection.runtime import INTEGRATION_INSPECTION
    from .backup_inventory.service import BACKUP_INVENTORY
    from .recorder_settings.service import RECORDER_SETTINGS
    from .script_traces import SCRIPT_TRACES
    from .marketplace_inventory import MARKETPLACE_INVENTORY, MarketplaceReader
    from .security_metadata import SECURITY_METADATA, SecurityMetadataReader
    from .thread_matter_topology import THREAD_MATTER_TOPOLOGY, TopologyReader
    from .entity_reconciliation.service import ENTITY_RECONCILIATION
    from .configuration_definitions.service import CONFIGURATION_DEFINITIONS
    from .incident_logs.service import INCIDENT_LOGS
    from .history_slices.service import HISTORY_SLICES
    from .history_slices.native import reader_factory as history_reader_factory
    from .search.core_reads import CoreReadSession
    from .tools.search import SEARCH
    from .search import config_files
    server = get_registered_server()
    audit = AuditLogger(
        settings.audit_path,
        settings.access_secret,
        enabled=settings.audit_enabled,
        max_payload_chars=settings.audit_max_payload_chars,
    )
    CORE_READMISSION.configure(
        settings,
        source=core_snapshot_source,
        audit_sink=audit.write,
    )
    INTEGRATION_INSPECTION.configure(HomeAssistantWebSocketClient(settings), CORE_READMISSION, settings)
    BACKUP_INVENTORY.configure(HomeAssistantWebSocketClient(settings), CORE_READMISSION, settings)
    # HAMCP-132/642: the native YAML reader (the configuration mount), one
    # fixed path set per purpose; no upstream route is involved.
    RECORDER_SETTINGS.configure(
        HomeAssistantWebSocketClient(settings), CORE_READMISSION, settings,
        yaml_reader_factory=lambda: config_files.native_yaml_config_reader(
            audit=audit, purpose="recorder_settings", known_secrets=SEARCH.known_secrets),
    )
    # HAMCP-232/145 §4b: dormant until a signed registry admits the profile.
    SCRIPT_TRACES.configure(HomeAssistantWebSocketClient(settings), CORE_READMISSION, settings)
    # HAMCP-290: core.marketplace_read is signed in sequence 18 for 2026.11.0.
    MARKETPLACE_INVENTORY.configure(MarketplaceReader(settings), CORE_READMISSION, settings)
    # HAMCP-134: dormant until a signed registry admits core.security_metadata_read.
    SECURITY_METADATA.configure(SecurityMetadataReader(settings), CORE_READMISSION, settings)
    # HAMCP-231: dormant until a signed registry admits core.thread_matter_topology_read.
    THREAD_MATTER_TOPOLOGY.configure(TopologyReader(settings), CORE_READMISSION, settings)
    ENTITY_RECONCILIATION.configure(HomeAssistantRestClient(settings), HomeAssistantWebSocketClient(settings),
                                    CORE_READMISSION, settings)
    CONFIGURATION_DEFINITIONS.configure(
        HomeAssistantRestClient(settings), HomeAssistantWebSocketClient(settings), CORE_READMISSION, settings,
        yaml_reader_factory=lambda: config_files.native_yaml_config_reader(
            audit=audit, purpose="configuration_definitions", known_secrets=SEARCH.known_secrets),
    )
    AUTOMATION_BASELINE_CAPTURE.configure(settings, CORE_READMISSION)
    # HAMCP-225: no I/O here; the trace watch poller starts with the listeners
    # and reads Core only under its own exact automation-trace lease.
    # HAMCP-431: the poller reads over one held connection.
    TRACE_SNAPSHOTS.configure(settings, CORE_READMISSION, audit=audit,
                              command=HomeAssistantWebSocketClient(settings).command,
                              watch_session=HeldWebSocketSession(settings))
    # HAMCP-131: no I/O here; the add-on credential is read per request.
    # HAMCP-220: Home Assistant's time zone is read per call from Core
    # /api/config under the tool's own core.basic_rest_read lease.
    INCIDENT_LOGS.configure(settings, HomeAssistantRestClient(settings), CORE_READMISSION)
    # HAMCP-511: no I/O here; each call reads Core history natively under the
    # tool's own core.basic_rest_read lease (no delegated route, no fallback).
    HISTORY_SLICES.configure(settings, reader_factory=history_reader_factory(settings))
    # HAMCP-501 W6: no I/O here; each call reads Core through one
    # CoreReadSession under its own lease. HAMCP-643: flow helpers are native (no
    # sub-call reader) and read the stored options from the config mount.
    SEARCH.configure(
        settings,
        session_factory=lambda reads: CoreReadSession(
            HomeAssistantRestClient(settings), HomeAssistantWebSocketClient(settings),
            CORE_READMISSION, reads,
        ),
    )
    gateway = AuthenticatedMcpGateway(
        server.streamable_http_app(),
        settings,
        audit,
        require_initial_catalog_reconciliation=bool(
            parse_upstream_dashboard_endpoint(
                settings.upstream_dashboard_mcp_url
            )
        ),
        execution_readiness=lambda: GOVERNANCE.readiness_state(),
        core_runtime=CORE_READMISSION,
    )
    UPSTREAM_OPERATIONAL_LIFECYCLE.configure(settings)

    def operational_runtime_snapshot():
        from .capabilities import (
            BETA_NATIVE_CAPABILITIES,
            CAPABILITIES,
            dynamic_upstream_capabilities,
        )
        from .version import BUILD_SHA, SERVER_VERSION

        upstream = UPSTREAM_READ_GATEWAY.health_snapshot()
        core = CORE_READMISSION.health_snapshot()
        governance = GOVERNANCE.health_summary()
        audit_state = audit.state()
        dependency = DEPENDENCY_ANALYSIS.health()
        return {
            "server_version": SERVER_VERSION,
            "build_sha": BUILD_SHA,
            "registered_tool_count": (
                len(CAPABILITIES)
                + len(BETA_NATIVE_CAPABILITIES)
                + len(dynamic_upstream_capabilities())
            ),
            "engineering_tool_count": (
                len(CAPABILITIES) + len(BETA_NATIVE_CAPABILITIES)
            ),
            "delegated_tool_count": len(dynamic_upstream_capabilities()),
            "governance_storage_status": (
                "healthy"
                if governance.get("storage_status") == "healthy"
                else str(governance.get("storage_status") or "unavailable")
            ),
            "governance_plan_count": governance.get("total_plans", 0),
            "audit_storage_status": (
                "healthy"
                if audit_state.get("write_failures") == 0
                and audit_state.get("target_configured")
                else "unavailable"
            ),
            "audit_write_failures": audit_state.get("write_failures", 0),
            "dependency_index_state": dependency.get("build_state"),
            "dependency_prewarm_state": dependency.get("prewarm_state"),
            "upstream_version": upstream.get(
                "observed_upstream_server_version"
            ),
            "upstream_protocol": upstream.get("observed_protocol_version"),
            "upstream_catalog_fingerprint": upstream.get(
                "observed_catalog_fingerprint"
            ),
            "upstream_admission_status": upstream.get("admission_status"),
            "core_version": core.get("observed_core_version"),
            "core_generation": core.get("current_generation"),
            "core_identity_agreement": core.get("identity_agreement"),
            "fallback_count": upstream.get("fallback_count", 0),
        }

    UPSTREAM_DASHBOARD.configure(settings)
    # HAMCP-640: dashboard reads are Core's own, under one CoreReadSession.
    CORE_DASHBOARD.configure(
        settings,
        lambda reads: CoreReadSession(
            HomeAssistantRestClient(settings), HomeAssistantWebSocketClient(settings),
            CORE_READMISSION, reads,
        ),
    )
    from .dashboard_analysis.runtime import DASHBOARD_ANALYSIS
    DASHBOARD_ANALYSIS.configure(settings, CORE_READMISSION, CORE_DASHBOARD)
    GOVERNANCE.configure(
        settings,
        audit,
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        None,
        UPSTREAM_OPERATIONAL_LIFECYCLE,
        runtime_snapshot=operational_runtime_snapshot,
        dashboard_provider=GovernedDashboardProvider(
            CORE_DASHBOARD,
            CoreDashboardSaver(command=HomeAssistantWebSocketClient(settings).command),
            CORE_READMISSION,
        ),
        core_runtime=CORE_READMISSION,
    )
    DEPENDENCY_ANALYSIS.configure(
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        secret=settings.access_secret,
        timeout=settings.ha_timeout_seconds,
        soft_ttl_seconds=settings.dependency_index_soft_ttl_seconds,
        hard_ttl_seconds=settings.dependency_index_hard_ttl_seconds,
        core_runtime=CORE_READMISSION,
    )
    RELIABILITY_ANALYSIS.configure(
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        secret=settings.access_secret,
        ha_token=settings.ha_token,
        timeout=settings.ha_timeout_seconds,
    )
    CHANGE_IMPACT_ANALYSIS.configure(
        DEPENDENCY_ANALYSIS.require().index,
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        secret=settings.access_secret,
        ha_token=settings.ha_token,
        timeout=settings.ha_timeout_seconds,
    )
    CONFIGURATION_INTEGRITY_ANALYSIS.configure(
        DEPENDENCY_ANALYSIS.require().index,
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        secret=settings.access_secret,
        ha_token=settings.ha_token,
        timeout=settings.ha_timeout_seconds,
    )
    INCIDENT_CORRELATION.configure(
        DEPENDENCY_ANALYSIS.require().index,
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        RELIABILITY_ANALYSIS.require().provider,
        secret=settings.access_secret,
        ha_token=settings.ha_token,
        timeout=settings.ha_timeout_seconds,
    )
    HANDOFF_GENERATION.configure(
        governance=GOVERNANCE,
        incident=INCIDENT_CORRELATION.require(),
        dependency_index=DEPENDENCY_ANALYSIS.require().index,
        rest_client=HomeAssistantRestClient(settings),
        health=HEALTH,
        secret=settings.access_secret,
        ha_token=settings.ha_token,
        timeout=settings.ha_timeout_seconds,
    )
    # Generic pure reads are admitted independently per tool. The dashboard
    # provider retains its own stricter mixed-tool contract and cannot disable
    # unrelated generic reads when only that contract is unavailable.
    UPSTREAM_READ_GATEWAY.configure(
        settings, core_runtime=CORE_READMISSION
    )
    DEPENDENCY_ANALYSIS.require().index.provider.script_reader_factory = (
        lambda: script_config.script_dependency_reader(audit=audit)
    )
    # HAMCP-227: reviewed dashboard list and analysis reads, diagnostic only.
    DEPENDENCY_ANALYSIS.require().index.provider.dashboard_reader_factory = (
        lambda: DASHBOARD_ANALYSIS.dependency_reader(audit=audit)
    )
    # HAMCP-264: the reviewed YAML reader under its own dependency_index purpose, diagnostic only.
    DEPENDENCY_ANALYSIS.require().index.provider.yaml_reader_factory = (
        lambda: config_files.native_yaml_config_reader(
            audit=audit, purpose="dependency_index", known_secrets=SEARCH.known_secrets)
    )
    DEPENDENCY_ANALYSIS.require().index.provider.options_reader_factory = SEARCH.options_reader
    # HAMCP-297: no safety trigger in production for device configuration (the
    # empty first-build trigger).
    for control in _direct_controls():
        _configure_direct_control(control, settings, audit)
    CORE_READMISSION.register_reconciliation_listener(
        UPSTREAM_READ_GATEWAY.request_core_reconciliation
    )
    HEALTH.configure(
        settings,
        audit,
        gateway,
        GOVERNANCE,
        DEPENDENCY_ANALYSIS,
        RELIABILITY_ANALYSIS,
        CHANGE_IMPACT_ANALYSIS,
        CONFIGURATION_INTEGRITY_ANALYSIS,
        INCIDENT_CORRELATION,
        HANDOFF_GENERATION,
        UPSTREAM_DASHBOARD,
        UPSTREAM_READ_GATEWAY,
        CORE_READMISSION,
        *(
            _DirectControlHealth(control.service)
            if control.service is not None
            else None
            for control in _direct_controls()
        ),
    )
    return gateway


def _configure_direct_control(control, settings: Settings, audit) -> None:
    """Build one direct control. HAMCP-879: when its stored records cannot be
    read it stays off, and so does every governed change."""

    control.require = functools.partial(_require_direct_control, control)
    try:
        control.configure(
            settings,
            CORE_READMISSION,
            HomeAssistantRestClient(settings),
            HomeAssistantWebSocketClient(settings),
            audit=audit,
        )
    except Exception as exc:
        code = storage_refusal_code(exc)
        if code is None:
            raise
        control.service = None
        GOVERNANCE.restrict(code, exc)
        GOVERNANCE.find_damaged_records()


def _require_direct_control(control):
    """What a direct control's write tool gets. HAMCP-879: no new write while
    governed changes are off; recovery and reads use ``service`` itself."""

    if GOVERNANCE.restricted:
        GOVERNANCE.require()
    return type(control).require(control)


class _DirectControlHealth:
    """One direct control for health; its damaged store is an answer, not an
    error, while governed changes are off (HAMCP-879)."""

    def __init__(self, service):
        self.service = service

    def health(self) -> dict:
        try:
            return self.service.health()
        except Exception as exc:
            code = storage_refusal_code(exc)
            if code is None or not GOVERNANCE.restricted:
                raise
            return {"configured": True, "status": "unavailable", "error_code": code}


async def _governed_changes_refused(_request, _exc: Exception) -> HTMLResponse:
    """HAMCP-879: a governed approval page while governed changes are off."""

    return HTMLResponse(
        approval_page(
            "Governed changes are refused",
            "<p>A stored record cannot be read. "
            f"Error code: {GOVERNANCE.storage_error}.</p>"
            f"<p>{STORAGE_REFUSAL_NEXT_STEP}</p>",
        ),
        status_code=503,
    )


def create_approval_application(settings=None):
    """Create the private Ingress application after governance is configured.

    HAMCP-205: every approval page verifies the requester's Home Assistant
    administrator role per request through the Supervisor-proxied Core
    WebSocket.
    """

    settings = settings or load_settings()
    verifier = AdministratorVerifier(HomeAssistantWebSocketClient(settings))
    if not GOVERNANCE.restricted:
        return create_ingress_web_application(
            GOVERNANCE, administrator_verifier=verifier
        )
    # HAMCP-879: refused logins keep their audit entry without the service,
    # and the governed pages say why they are closed.
    web = create_ingress_web_application(
        GOVERNANCE,
        administrator_verifier=verifier,
        audit_sink=GOVERNANCE.audit.write if GOVERNANCE.audit is not None else None,
    )
    web.add_exception_handler(GovernanceError, _governed_changes_refused)
    return web


@contextmanager
def _startup_phase(phase: str):
    """Log one ``startup_phase_timing`` event when a startup phase ends.

    HAMCP-350 (b1): the caller may add bounded closed-vocabulary details to
    the yielded dict. The event is written on success, failure and
    cancellation; it never carries exception text.
    """

    started = time.monotonic()
    details: dict = {}
    outcome = "failed"
    try:
        yield details
        outcome = details.pop("outcome", "completed")
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        details.pop("outcome", None)
        log_event(
            get_logger("application"),
            logging.INFO if outcome in {"completed", "skipped"} else logging.WARNING,
            STARTUP_PHASE_EVENT,
            "Startup phase finished.",
            context={
                "phase": phase,
                "outcome": outcome,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
                **details,
            },
        )


def _observe_listener_start(server, started: asyncio.Event) -> bool:
    """Time the MCP listener's startup and signal when it accepts connections.

    Returns ``False`` for a listener without a uvicorn ``startup`` coroutine;
    the caller then starts the readiness deadline without waiting for it.
    """

    startup = getattr(server, "startup", None)
    if not callable(startup):
        return False
    created = time.monotonic()

    async def observed_startup(*args, **kwargs):
        listening = False
        try:
            result = await startup(*args, **kwargs)
            listening = bool(getattr(server, "started", False)) and not bool(
                getattr(server, "should_exit", False)
            )
            return result
        finally:
            log_event(
                get_logger("application"),
                logging.INFO if listening else logging.WARNING,
                STARTUP_PHASE_EVENT,
                "Startup phase finished.",
                context={
                    "phase": "listener_start",
                    "outcome": "completed" if listening else "failed",
                    "duration_ms": round((time.monotonic() - created) * 1000, 1),
                },
            )
            if listening:
                started.set()

    server.startup = observed_startup
    return True


async def _initial_reconcile_finished_within_deadline(
    reconcile: asyncio.Future,
    listener_started: asyncio.Event | None,
    deadline_seconds: float,
) -> bool:
    """Wait for the reconcile, or ``deadline_seconds`` after the listener starts."""

    if listener_started is not None:
        waiter = asyncio.ensure_future(listener_started.wait())
        try:
            await asyncio.wait(
                {reconcile, waiter}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            waiter.cancel()
        if reconcile.done():
            return True
    done, _ = await asyncio.wait({reconcile}, timeout=deadline_seconds)
    return bool(done)


def _bounded_upstream_status() -> dict:
    snapshot = UPSTREAM_READ_GATEWAY.health_snapshot()
    if not isinstance(snapshot, dict):
        return {}
    return {
        key: snapshot.get(key)
        for key in (
            "reconciliation_status",
            "last_discovery_failure_category",
        )
        if isinstance(snapshot.get(key), str)
    }


async def _supervise_upstream_reconciliation(
    gateway: AuthenticatedMcpGateway,
    *,
    listener_started: asyncio.Event | None = None,
    deadline_seconds: float = INITIAL_RECONCILIATION_READINESS_DEADLINE_SECONDS,
) -> None:
    """Publish the first stable catalog, waiting a bounded time for it.

    HAMCP-350 (Josh, 2026-11-09): when the first ha-mcp reconcile has not
    returned ``deadline_seconds`` after the MCP listener starts, the endpoint
    accepts MCP requests with the Engineering-native catalog while the same
    reconcile keeps retrying. Delegated tools stay unregistered until it
    admits them, and ``/ready`` stays pending until it returns.
    """

    server = get_registered_server()
    initial_snapshot = None
    if getattr(gateway, "initial_catalog_reconciliation_required", False):
        with _startup_phase("first_reconcile") as phase:
            reconcile = asyncio.ensure_future(
                UPSTREAM_READ_GATEWAY.reconcile_until_initialized(server)
            )
            try:
                if not await _initial_reconcile_finished_within_deadline(
                    reconcile, listener_started, deadline_seconds
                ):
                    gateway.mark_initial_catalog_deadline_elapsed()
                    phase["readiness_deadline_elapsed"] = True
                    log_event(
                        get_logger("application"),
                        logging.WARNING,
                        "initial_reconciliation_deadline_elapsed",
                        "Serving Engineering-native tools; delegated ha-mcp "
                        "tools stay unavailable until ha-mcp is admitted.",
                        context={
                            "deadline_seconds": deadline_seconds,
                            **_bounded_upstream_status(),
                        },
                    )
                initial_snapshot = await reconcile
            finally:
                if not reconcile.done():
                    reconcile.cancel()
            phase.setdefault("readiness_deadline_elapsed", False)
            if isinstance(initial_snapshot, dict) and isinstance(
                initial_snapshot.get("reconciliation_status"), str
            ):
                phase["reconciliation_status"] = initial_snapshot[
                    "reconciliation_status"
                ]
        gateway.mark_initial_catalog_reconciled()
    else:
        with _startup_phase("first_reconcile") as phase:
            phase["outcome"] = "skipped"
    await UPSTREAM_READ_GATEWAY.supervise_reconciliation(
        server,
        initial_snapshot=initial_snapshot,
    )


async def _recover_direct_controls(trigger: str, *, strict: bool) -> None:
    """HAMCP-879: a direct control has its own records and its own recovery.

    It runs while governed changes are off. A control whose own records cannot
    be read does not hold up the others.
    """

    for control in _direct_controls():
        if control.service is None:
            continue
        try:
            await control.service.recover_once()
        except Exception as exc:
            if strict and storage_refusal_code(exc) is None:
                raise
            log_event(
                get_logger("operational_reconciliation"),
                logging.WARNING,
                "direct_control_recovery_pass_failed",
                "Direct control recovery will retry.",
                context={
                    "control": type(control).__name__,
                    "trigger": trigger,
                    "error_type": type(exc).__name__,
                },
            )


async def _recover_each_direct_control() -> None:
    """One recovery pass of every direct control; the first error ends it."""

    if FAN_OPERATIONS.service is not None:
        await FAN_OPERATIONS.service.recover_once()
    if POWER_OPERATIONS.service is not None:
        await POWER_OPERATIONS.service.recover_once()
    if HELPER_VALUE_OPERATIONS.service is not None:
        await HELPER_VALUE_OPERATIONS.service.recover_once()
    if DEVICE_CONFIGURATION_OPERATIONS.service is not None:
        await DEVICE_CONFIGURATION_OPERATIONS.service.recover_once()


async def _start_restricted(trigger: str) -> None:
    """HAMCP-879: a start with governed changes off. No job keeps using a
    service that was built before the damage was met."""

    await GOVERNANCE.close_retired()
    GOVERNANCE.log_restricted()
    await _recover_direct_controls(trigger, strict=True)


async def _run_f3_recovery_pass(trigger: str, *, strict: bool = False) -> None:
    """Run the one bounded F3 scheduler plus legacy read-only migration input."""

    logger = get_logger("operational_reconciliation")
    service = GOVERNANCE.service
    if service is None:
        if not GOVERNANCE.restricted:
            return
        if strict:
            await _start_restricted(trigger)
        else:
            await _recover_direct_controls(trigger, strict=False)
        return
    try:
        if service.f3_runtime is not None:
            # HAMCP-879: at a start the direct controls go first. A record they
            # cannot read turns governed changes off before any of those is
            # settled or gives back a lock.
            if strict:
                await _recover_each_direct_control()
            await service.f3_runtime.recover_once(trigger)
            if not strict:
                await _recover_each_direct_control()
        elif strict:
            raise RuntimeError("F3 runtime is not initialized")
        # Task rehydration validates durable authority and deadlines first.
        # Historical Beta 19 tasks remain under their original read-only
        # authority; this compatibility input never claims an F3 child.
        await service.reconcile_execution_tasks(trigger=trigger)
        await service.reconcile_operational_plans(trigger=trigger)
    except Exception as exc:
        if strict:
            code = storage_refusal_code(exc)
            if code is None:
                raise
            GOVERNANCE.restrict(code, exc)
            await run_bulk(GOVERNANCE.find_damaged_records)
            await _start_restricted(trigger)
            return
        # A failed readback pass remains represented by the persisted
        # verification-required plan and is retried on the next pass.
        log_event(
            logger,
            logging.WARNING,
            "operational_reconciliation_pass_failed",
            "Operational readback reconciliation will retry.",
            context={
                "trigger": trigger,
                "error_type": type(exc).__name__,
            },
        )
        return
    # HAMCP-879: old ended records go only at the end of a start that left
    # governed changes on. An error here keeps the server and them running.
    if strict and service.f3_runtime.readiness_state()["execution_ready"]:
        try:
            service.run_retention_cleanup()
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "governance_retention_failed",
                "Old ended records were not all removed. The next start "
                "tries again.",
                context={
                    "trigger": trigger,
                    "error_type": type(exc).__name__,
                },
            )


async def _supervise_f3_recovery(*, perform_startup: bool = True) -> None:
    """Own the sole startup and 30-second periodic recovery cadence."""

    if perform_startup:
        await _run_f3_recovery_pass("startup")
    while True:
        await asyncio.sleep(30)
        await _run_f3_recovery_pass("periodic")


# Compatibility call points for tests and external process supervisors. They
# delegate into the same authority and never create another loop.
async def _run_operational_reconciliation_pass(trigger: str) -> None:
    await _run_f3_recovery_pass(trigger)


async def _supervise_operational_reconciliation() -> None:
    await _supervise_f3_recovery()


async def _serve(settings: Settings) -> None:
    """Run distinct MCP and Ingress listeners in one supervised process."""

    # HAMCP-801/804: bulk thread work runs on its own bounded pool, so the
    # default executor stays free for DNS and the approval gate.
    BULK_EXECUTOR.start()
    # R1-05: every exit, a failed start or a failed teardown included,
    # closes the pool.
    try:
        with _startup_phase("store_load"):
            gateway = create_application(settings)
        # Tests and embedding callers may replace ``create_application`` with a
        # pre-built gateway.  The production composition above always configures
        # Core authority before this point; an intentionally unconfigured test
        # double has no Core endpoint to probe.
        core_reconciliation_enabled = (
            isinstance(gateway, AuthenticatedMcpGateway)
            and CORE_READMISSION.configured
        )
        with _startup_phase("core_boot") as phase:
            if core_reconciliation_enabled:
                await CORE_READMISSION.reconcile_until_initialized()
            else:
                phase["outcome"] = "skipped"
        # No public listener exists until stores, registry, ownership, and the
        # initial cheap recovery pass have all succeeded.
        with _startup_phase("f3_recovery") as phase:
            if isinstance(gateway, AuthenticatedMcpGateway):
                await _run_f3_recovery_pass("startup", strict=True)
            else:
                phase["outcome"] = "skipped"
        # HAMCP-097: validate retained history in the background, after strict
        # recovery; health reports it as in progress until it completes.
        historical_validation_task = (
            GOVERNANCE.start_historical_validation()
            if isinstance(gateway, AuthenticatedMcpGateway)
            else None
        )

        notification_manager = (
            GOVERNANCE.service.approval_notifications
            if GOVERNANCE.service is not None
            else None
        )
        notification_task = None
        if notification_manager is not None and notification_manager.configured:
            # HAMCP-610: the same configured service carries the trace watch push.
            TRACE_SNAPSHOTS.attach_notifier(notification_manager)
            notification_manager.reconcile_pending(
                GOVERNANCE.require().pending_external_reviews()
            )
            notification_task = asyncio.create_task(
                notification_manager.run(),
                name="approval-notification-worker",
            )

        mcp_server = create_mcp_listener(
            secret_paths.ResponseGuard(gateway),
            port=settings.port,
            log_level=settings.log_level.lower(),
        )
        listener_started = asyncio.Event()
        if not _observe_listener_start(mcp_server, listener_started):
            listener_started = None
        try:
            approval_server = uvicorn.Server(
                uvicorn.Config(
                    secret_paths.ResponseGuard(create_approval_application(settings)),
                    host="0.0.0.0",
                    port=settings.ingress_port,
                    log_level=settings.log_level.lower(),
                    access_log=False,
                    log_config=uvicorn_log_config(),
                )
            )
            # Let the MCP server own process signals. The private listener follows its
            # lifecycle so container shutdown cannot leave an independent authority
            # process running.
            approval_server.install_signal_handlers = lambda: None
            mcp_task = asyncio.create_task(mcp_server.serve())
            approval_task = asyncio.create_task(approval_server.serve())
            upstream_reconciliation_task = asyncio.create_task(
                _supervise_upstream_reconciliation(
                    gateway, listener_started=listener_started
                ),
                name="upstream-read-gateway-reconciliation",
            )
            core_reconciliation_task = (
                asyncio.create_task(
                    CORE_READMISSION.supervise(),
                    name="home-assistant-core-capability-reconciliation",
                )
                if core_reconciliation_enabled
                else None
            )
            operational_reconciliation_task = asyncio.create_task(
                _supervise_f3_recovery(perform_startup=False),
                name="f3-central-recovery-coordinator",
            )
            registry_refresh_task = (
                asyncio.create_task(UPSTREAM_DASHBOARD.refresh_registry_at_startup())
                if settings.upstream_trust_registry_enabled
                else None
            )
            prewarm_task = (
                DEPENDENCY_ANALYSIS.start_prewarm(
                    startup_delay_seconds=settings.prewarm_startup_delay_seconds,
                    retry_delay_seconds=settings.prewarm_retry_delay_seconds,
                )
                if settings.prewarm_enabled and DEPENDENCY_ANALYSIS.service is not None
                else None
            )
            trace_watch_task = (
                TRACE_SNAPSHOTS.start_poller()
                if isinstance(gateway, AuthenticatedMcpGateway)
                else None
            )
            try:
                supervised_tasks = {
                    mcp_task,
                    approval_task,
                    upstream_reconciliation_task,
                    operational_reconciliation_task,
                }
                if core_reconciliation_task is not None:
                    supervised_tasks.add(core_reconciliation_task)
                done, _ = await asyncio.wait(
                    supervised_tasks,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                # Either listener ending is a process-level event. A failed private
                # authority listener must never leave a seemingly healthy MCP listener
                # running without its required approval channel.
                for task in done:
                    exception = task.exception()
                    if exception is not None:
                        raise exception
            finally:
                mcp_server.should_exit = True
                approval_server.should_exit = True
                upstream_reconciliation_task.cancel()
                if core_reconciliation_task is not None:
                    core_reconciliation_task.cancel()
                operational_reconciliation_task.cancel()
                if historical_validation_task is not None:
                    historical_validation_task.cancel()
                if notification_task is not None:
                    notification_task.cancel()
                await asyncio.gather(mcp_task, approval_task, return_exceptions=True)
                await asyncio.gather(upstream_reconciliation_task, return_exceptions=True)
                if core_reconciliation_task is not None:
                    await asyncio.gather(
                        core_reconciliation_task, return_exceptions=True
                    )
                await asyncio.gather(
                    operational_reconciliation_task, return_exceptions=True
                )
                if notification_task is not None:
                    await asyncio.gather(notification_task, return_exceptions=True)
                if historical_validation_task is not None:
                    await asyncio.gather(
                        historical_validation_task, return_exceptions=True
                    )
                if registry_refresh_task is not None:
                    await asyncio.gather(registry_refresh_task, return_exceptions=True)
                if FAN_OPERATIONS.service is not None:
                    await FAN_OPERATIONS.service.close()
                if POWER_OPERATIONS.service is not None:
                    await POWER_OPERATIONS.service.close()
                if HELPER_VALUE_OPERATIONS.service is not None:
                    await HELPER_VALUE_OPERATIONS.service.close()
                if DEVICE_CONFIGURATION_OPERATIONS.service is not None:
                    await DEVICE_CONFIGURATION_OPERATIONS.service.close()
                await DEPENDENCY_ANALYSIS.shutdown()
                if trace_watch_task is not None:
                    await TRACE_SNAPSHOTS.shutdown()
        finally:
            finish_mcp_observation(mcp_server)
    finally:
        BULK_EXECUTOR.shutdown()


def main() -> None:
    # HAMCP-288: every write to stdout/stderr (log handlers, uvicorn,
    # tracebacks, print) is redacted line by line once the path is known.
    secret_paths.install_stream_guard()
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        configure_logging("INFO")
        log_event(get_logger("application"), logging.ERROR, "startup_validation_failed",
                  exc.safe_message, context=exc.details)
        sys.exit("FATAL: beta configuration validation failed; review structured logs")
    secret_paths.configure(settings.upstream_dashboard_mcp_url)
    configure_secret_set(settings)
    configure_logging(settings.log_level)
    logger = get_logger("application")
    try:
        validate_settings(settings)
    except ConfigurationError as exc:
        log_event(
            logger,
            logging.ERROR,
            "startup_validation_failed",
            exc.safe_message,
            context=exc.details,
            secret=settings.access_secret,
        )
        sys.exit("FATAL: beta configuration validation failed; review structured logs")
    log_event(
        logger,
        logging.INFO,
        "server_starting",
        "HA MCP Engineering Server Beta is starting.",
        context={
            "port": settings.port,
            "ingress_port": settings.ingress_port,
            "runtime": "home_assistant_addon" if os.environ.get("SUPERVISOR_TOKEN") else "standalone",
            "redaction_enabled": settings.redaction_enabled,
            "mcp_inbound_policy": compile_policy(
                settings.mcp_allowed_hosts, settings.mcp_allowed_origins, settings.port,
            ).summary(),
            "approval_notifications": {
                "configured": bool(settings.approval_notification_service),
                "authority": "none",
            },
            "upstream_dashboard": {
                "configured": bool(settings.upstream_dashboard_mcp_url),
                "credential_present": bool(
                    parse_upstream_dashboard_endpoint(
                        settings.upstream_dashboard_mcp_url
                    )
                ),
                "trust_registry_enabled": settings.upstream_trust_registry_enabled,
            },
        },
        secret=settings.access_secret,
    )
    asyncio.run(_serve(settings))
