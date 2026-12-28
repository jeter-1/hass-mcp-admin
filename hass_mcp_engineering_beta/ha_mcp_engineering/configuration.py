"""Beta-only configuration loading."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .errors import ConfigurationError
from .inbound_security import option_list

OPTIONS_PATH = Path(os.environ.get("HAMCP_OPTIONS_PATH", "/data/options.json"))
MIN_ACCESS_SECRET_LENGTH = 24
MAX_TRUSTED_PROXY_CIDRS = 64

DEFAULT_DESTRUCTIVE_SERVICES = (
    "lock.unlock",
    "lock.open",
    "cover.open_cover",
    "alarm_control_panel.alarm_disarm",
    "homeassistant.restart",
    "homeassistant.stop",
)


@dataclass(frozen=True)
class Settings:
    ha_url: str
    ha_token: str
    access_secret: str
    port: int
    audit_path: str
    rate_limit_per_minute: int
    rate_limit_burst: int
    destructive_services: frozenset[str]
    audit_enabled: bool = True
    audit_max_payload_chars: int = 8192
    log_level: str = "INFO"
    ha_timeout_seconds: float = 60.0
    response_size_limit: int = 60_000
    redaction_enabled: bool = True
    governance_path: str = "/data/governance/change_plans"
    governance_retention_days: int = 90
    trust_cf_connecting_ip: bool = False
    trusted_proxy_cidrs: tuple[str, ...] = ()
    ingress_port: int = 8110
    approval_notification_service: str = field(default="", repr=False)
    ha_core_release_registry_enabled: bool = False
    ha_core_release_registry_public_key: str = field(default="", repr=False)
    # ``dependency_index_prewarm`` is retained as an options compatibility alias.
    dependency_index_prewarm: bool = False
    prewarm_enabled: bool = True
    prewarm_startup_delay_seconds: float = 45.0
    prewarm_retry_delay_seconds: float = 300.0
    dependency_index_soft_ttl_seconds: float = 600.0
    dependency_index_hard_ttl_seconds: float = 3600.0
    mcp_allowed_hosts: tuple[str, ...] | None = field(default=None, repr=False)
    mcp_allowed_origins: tuple[str, ...] = field(default=(), repr=False)
    # HAMCP-134: which variable supplied the Core URL and token.  Only the
    # source name is recorded, never a value.  ``unknown`` is the default for
    # settings not built by ``load_settings`` (tests, embedders), so the
    # security metadata identity rule cannot claim the Supervisor topology.
    ha_url_source: str = "unknown"
    ha_token_source: str = "unknown"

    @property
    def api_url(self) -> str:
        return f"{self.ha_url}/api"

    @property
    def websocket_url(self) -> str:
        parsed = urlsplit(self.ha_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        base_path = parsed.path.rstrip("/")
        if parsed.hostname == "supervisor" and base_path == "/core":
            path = "/core/websocket"
        else:
            path = f"{base_path}/api/websocket"
        return urlunsplit((scheme, parsed.netloc, path, "", ""))


def _read_options(path: Path = OPTIONS_PATH) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def load_settings() -> Settings:
    options = _read_options()
    try:
        allowed_hosts = option_list(options, "mcp_allowed_hosts", None)
        allowed_origins = option_list(options, "mcp_allowed_origins", ())
    except ValueError:
        raise ConfigurationError(
            "Invalid MCP inbound policy configuration.",
            details={"issues": ["invalid_inbound_policy_list"]},
        ) from None
    ha_url = os.environ.get("HA_URL", "http://supervisor/core").rstrip("/")
    ha_url_source = "ha_url_env" if "HA_URL" in os.environ else "default"
    token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HA_TOKEN", "")
    if os.environ.get("SUPERVISOR_TOKEN"):
        ha_token_source = "supervisor_token"
    elif os.environ.get("HA_TOKEN"):
        ha_token_source = "ha_token"
    else:
        ha_token_source = "none"
    secret = (options.get("access_secret") or os.environ.get("ACCESS_SECRET", "")).strip()
    destructive = options.get("destructive_services") or DEFAULT_DESTRUCTIVE_SERVICES
    configured_proxies = options.get("trusted_proxy_cidrs", [])
    if not isinstance(configured_proxies, (list, tuple)):
        configured_proxies = [configured_proxies]
    return Settings(
        ha_url=ha_url,
        ha_token=token,
        ha_url_source=ha_url_source,
        ha_token_source=ha_token_source,
        access_secret=secret,
        port=int(os.environ.get("MCP_PORT", "8100")),
        mcp_allowed_hosts=allowed_hosts,
        mcp_allowed_origins=allowed_origins,
        audit_path=str(options.get("audit_path", os.environ.get("AUDIT_PATH", "/data/audit.jsonl"))),
        rate_limit_per_minute=int(options.get("rate_limit_per_minute", 120)),
        rate_limit_burst=int(options.get("rate_limit_burst", 25)),
        destructive_services=frozenset(destructive),
        audit_enabled=bool(options.get("audit_enabled", True)),
        audit_max_payload_chars=int(options.get("audit_max_payload_chars", 8192)),
        log_level=str(options.get("log_level", os.environ.get("LOG_LEVEL", "INFO"))).upper(),
        ha_timeout_seconds=float(options.get("ha_timeout_seconds", 60)),
        response_size_limit=int(options.get("response_size_limit", 60_000)),
        redaction_enabled=bool(options.get("redaction_enabled", True)),
        governance_path=os.environ.get(
            "GOVERNANCE_PATH", "/data/governance/change_plans"
        ),
        governance_retention_days=int(os.environ.get("GOVERNANCE_RETENTION_DAYS", "90")),
        trust_cf_connecting_ip=bool(options.get("trust_cf_connecting_ip", False)),
        trusted_proxy_cidrs=tuple(
            str(value).strip() for value in configured_proxies if str(value).strip()
        ),
        ingress_port=int(os.environ.get("APPROVAL_INGRESS_PORT", "8110")),
        approval_notification_service=str(
            options.get("approval_notification_service", "") or ""
        ).strip(),
        dependency_index_prewarm=bool(options.get("dependency_index_prewarm", False)),
        ha_core_release_registry_enabled=bool(
            options.get("ha_core_release_registry_enabled", False)
        ),
        ha_core_release_registry_public_key=str(
            options.get("ha_core_release_registry_public_key", "") or ""
        ).strip(),
        # RC2dev4 stored ``dependency_index_prewarm: false`` as its default.
        # Treating that legacy default as authoritative would silently disable
        # RC2dev5 prewarming on upgrades. The new key is the sole control; its
        # absence selects the safe beta default.
        prewarm_enabled=bool(options.get("prewarm_enabled", True)),
        prewarm_startup_delay_seconds=float(
            options.get("prewarm_startup_delay_seconds", 45)
        ),
        prewarm_retry_delay_seconds=float(
            options.get("prewarm_retry_delay_seconds", 300)
        ),
        dependency_index_soft_ttl_seconds=float(
            options.get("dependency_index_soft_ttl_seconds", 600)
        ),
        dependency_index_hard_ttl_seconds=float(
            options.get("dependency_index_hard_ttl_seconds", 3600)
        ),
    )
