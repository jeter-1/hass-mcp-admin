"""Backup-create error and result types (HAMCP-644).

Backup create no longer dispatches through ha-mcp: it goes to Core's own
WebSocket API through ``providers/native_operational.py``.  The reviewed
ha-mcp backup provider, its ``ha_manage_backup`` transport and its
release-catalog gate were removed with that change.  What remains is the
bounded error type and result shape the governed gateway and the legacy plan
contract (``upstream_operational_backup``) still name, so persisted plans
written before the change keep validating.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# The provider name that plans created before HAMCP-644 carry.  It is a
# compatibility label only; nothing dispatches to it any more.
PROVIDER_ID = "upstream_operational_backup"


class OperationalBackupProviderError(RuntimeError):
    """Bounded provider failure with explicit dispatch evidence."""

    def __init__(
        self,
        category: str,
        *,
        dispatched: bool,
        operation_id: str | None = None,
    ) -> None:
        super().__init__("The governed backup provider could not complete the request.")
        self.category = category
        self.dispatched = dispatched
        self.operation_id = operation_id


@dataclass(frozen=True)
class BackupDispatchResult:
    backup_id: str | None
    operation_id: str | None
    name: str
    date: str | None
    size_bytes: int | None
    provider_evidence: Any
