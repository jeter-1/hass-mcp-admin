"""Structured, bounded, secret-safe beta audit records."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import fcntl
import json
import logging
import os
import re
from typing import Any, Iterable

from .errors import client_error_category
from .logging_config import get_logger, log_event, redact_data
from .sanitization import ReferenceMarkerRegistry
from .version import SERVER_VERSION

AUDIT_MAX_BYTES = 5 * 1024 * 1024
AUTH_FAILURE_EVENT = "auth_failure"
AUTH_FAILURE_THROTTLED_EVENT = "auth_failure_throttled"
RATE_LIMITED_EVENT = "rate_limited"
AUDIT_EVENT_ID_PATTERN = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class AuditRecord:
    request_id: str
    tool_name: str | None
    capability_classification: str | None
    operation_category: str | None
    access: str | None
    authenticated: bool
    caller_id: str | None
    parameters: dict[str, Any] = field(default_factory=dict)
    result_status: str = "unknown"
    error_code: str | None = None
    duration_ms: float | None = None
    ha_endpoint_categories: list[str] = field(default_factory=list)
    resource_ids: dict[str, str] = field(default_factory=dict)
    analysis_summary: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    server_version: str = SERVER_VERSION
    event: str = "tool_call"
    # HAMCP-602 (D8): a client-sent label, never authenticated. Both fields are
    # written only when a label passed the screen.
    session_label: str | None = None
    session_label_authoritative: bool = False

    def as_dict(self) -> dict[str, Any]:
        record = asdict(self)
        if self.session_label is None:
            del record["session_label"], record["session_label_authoritative"]
        return record


class AuditLogger:
    def __init__(
        self,
        path: str,
        access_secret: str,
        *,
        enabled: bool = True,
        max_payload_chars: int = 8192,
    ):
        self.path = path
        self.access_secret = access_secret
        self.enabled = enabled
        self.max_payload_chars = max_payload_chars
        self.write_failures = 0
        self.last_error: str | None = None
        self.logger = get_logger("audit")

    def sanitize(
        self,
        entry: dict[str, Any],
        *,
        registry: ReferenceMarkerRegistry | None = None,
    ) -> dict[str, Any]:
        # HAMCP-191 D4: ``registry`` is the identity record of the request
        # the entry describes; only markers Engineering produced in that
        # request survive, by object identity.
        safe = redact_data(
            entry,
            secret=self.access_secret,
            max_string=1024,
            registry=registry,
        )
        encoded = json.dumps(safe, default=str, sort_keys=True)
        if len(encoded) <= self.max_payload_chars:
            return safe
        return {
            "event": safe.get("event", "audit_record"),
            "request_id": safe.get("request_id"),
            **(
                {"audit_event_id": safe["audit_event_id"]}
                if "audit_event_id" in safe
                else {}
            ),
            "server_version": safe.get("server_version", SERVER_VERSION),
            "result_status": safe.get("result_status", "unknown"),
            "payload_truncated": True,
            "original_size": len(encoded),
        }

    @staticmethod
    def _idempotency_key(entry: dict[str, Any]) -> str | None:
        value = entry.get("audit_event_id")
        if isinstance(value, str) and AUDIT_EVENT_ID_PATTERN.fullmatch(value):
            return value
        return None

    def _idempotency_keys(self) -> set[str]:
        values: set[str] = set()
        for candidate in (self.path, self.path + ".1"):
            try:
                with open(candidate, "r", encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            item = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(item, dict):
                            identity = self._idempotency_key(item)
                            if identity is not None:
                                values.add(identity)
            except FileNotFoundError:
                continue
        return values

    def _write_safe_unlocked(self, safe: dict[str, Any]) -> None:
        if (
            os.path.exists(self.path)
            and os.path.getsize(self.path) > AUDIT_MAX_BYTES
        ):
            os.replace(self.path, self.path + ".1")
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(safe, default=str, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def write_batch(
        self,
        entries: Iterable[AuditRecord | dict[str, Any]],
        *,
        registry: ReferenceMarkerRegistry | None = None,
    ) -> int:
        """Append one replay batch with a single retained-log identity scan."""

        raw_entries = tuple(entries)
        if not self.enabled:
            return len(raw_entries)
        safe_entries: list[dict[str, Any]] = []
        for entry in raw_entries:
            raw = (
                entry.as_dict()
                if isinstance(entry, AuditRecord)
                else dict(entry)
            )
            safe = self.sanitize(raw, registry=registry)
            safe.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
            safe.setdefault("server_version", SERVER_VERSION)
            safe_entries.append(safe)
        completed = 0
        try:
            with open(self.path + ".lock", "a+b") as lock_handle:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
                try:
                    identities = tuple(
                        self._idempotency_key(safe) for safe in safe_entries
                    )
                    retained_ids = (
                        self._idempotency_keys()
                        if any(identity is not None for identity in identities)
                        else set()
                    )
                    for safe, identity in zip(
                        safe_entries, identities, strict=True
                    ):
                        if identity is not None and identity in retained_ids:
                            completed += 1
                            continue
                        self._write_safe_unlocked(safe)
                        if identity is not None:
                            retained_ids.add(identity)
                        completed += 1
                finally:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            self.last_error = None
            return completed
        except OSError as exc:
            self.write_failures += 1
            self.last_error = client_error_category(exc)
            log_event(
                self.logger,
                logging.ERROR,
                "audit_write_failed",
                "Audit output could not be written.",
                context={"error_type": type(exc).__name__},
            )
            return completed

    def write(
        self,
        entry: AuditRecord | dict[str, Any],
        *,
        registry: ReferenceMarkerRegistry | None = None,
    ) -> bool:
        return self.write_batch((entry,), registry=registry) == 1

    def state(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "target_configured": bool(self.path),
            "write_failures": self.write_failures,
            "last_error_category": self.last_error,
            "redaction_enabled": True,
            "max_payload_chars": self.max_payload_chars,
        }
