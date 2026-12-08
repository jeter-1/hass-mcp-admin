"""Sequential fixed reads of Core backup state and the runtime holder."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
import time
from typing import Any, Callable

from .. import paging
from ..errors import (
    AuthorizationError,
    GovernanceError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..observability import METRICS
from ..request_context import current_caller_id, current_telemetry
from . import contracts as c
from . import report
from .projection import Projector, project_backups, project_config


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# HAMCP-528: a continuation page keeps only these whole-read facts; the
# summary, schedule, failures and signals are on the first page.
LATER_PAGE_KEYS = (
    "schema", "completeness", "omissions", "omission_reason_count",
    "completeness_reasons", "redaction",
    "sources", "observed_at",
)
# Room for the omission entry and count digits a page cut can add after the
# page is measured.
PAGE_SLACK_CHARS = 256


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


def _backup_identity(backup: dict) -> str:
    # The date as well as the id: a withheld-mode alias is per response.
    return _compact([backup["backup_id"], backup["date"]])


def _encryption_key(raw: Any, read_complete: bool) -> tuple[bool, str | None]:
    """(key_known, key): the stored key, only so the sanitizer can withhold it.

    The key is known only when the configuration was read and its field is
    present and either null or a string. A failed read, a malformed
    configuration or a missing or invalid field leaves it unknown, and the
    projector then withholds all upstream text (projection.py).
    """

    config = raw.get("config") if read_complete and type(raw) is dict else None
    create = config.get("create_backup") if type(config) is dict else None
    if type(create) is not dict or "password" not in create:
        return False, None
    password = create["password"]
    if password is None:
        return True, None
    if type(password) is str:
        return True, password or None
    return False, None


class BackupInventoryService:
    def __init__(self, client, core_runtime, *, known_secrets: tuple[str, ...] = (),
                 clock: Callable[[], datetime] = utc_now):
        self.client = client
        self.core_runtime = core_runtime
        self.known_secrets = tuple(secret for secret in known_secrets if secret)
        self.clock = clock

    def authority(self):
        status = self.core_runtime.route_status(c.CORE_REQUIREMENTS)
        observation = self.core_runtime.current_observation
        telemetry = current_telemetry()
        if (status.get("available") is not True or observation is None
                or telemetry is None or telemetry.core_dispatch_authorizer is None
                or not telemetry.authorize_core_dispatch()):
            raise c.BackupInventoryError("authority_unavailable")
        return status["generation"], observation.version

    async def _read(self, command, source_id: str, authority, sources: list[dict]):
        if self.authority() != authority:
            raise c.BackupInventoryError("authority_unavailable")
        telemetry = current_telemetry()
        attempts_before = telemetry.ha_request_count if telemetry else 0
        before = time.monotonic()
        raw, reason = None, None
        try:
            raw = await self.client.command(dict(command))
        except asyncio.CancelledError:
            raise
        except AuthorizationError:
            reason = "permission_failure"
        except HomeAssistantTimeoutError:
            reason = "timeout"
        except HomeAssistantUnavailableError:
            reason = "home_assistant_unavailable"
        except HomeAssistantApiError:
            reason = "command_failed"
        except Exception:
            # Exception text and provider values never enter the report.
            reason = "source_unavailable"
        finally:
            METRICS.record_provider_result(
                "direct_ha_api", "failed" if reason else "complete",
                dispatched=bool(telemetry and telemetry.ha_request_count > attempts_before),
            )
        sources.append({
            "source_id": source_id,
            "command": command["type"],
            "status": "unavailable" if reason else "complete",
            "reason": reason,
            "duration_ms": round((time.monotonic() - before) * 1000, 3),
        })
        if reason == "permission_failure":
            # Lost admin authority is not partial evidence; it fails closed.
            raise c.BackupInventoryError("permission_failure")
        if self.authority() != authority:
            raise c.BackupInventoryError("authority_unavailable")
        return raw

    async def inventory(self, limit: int, cursor: str = "") -> dict:
        limit = c.validate_arguments({"limit": limit, "cursor": cursor})
        if current_caller_id() == "anonymous":
            raise c.BackupInventoryError("authority_unavailable")
        codec = c.BACKUP_INVENTORY_CURSORS
        fingerprint = codec.fingerprint({})
        # Refused before any read (PC-1).
        position = paging.open_cursor(codec, cursor, fingerprint)
        authority = self.authority()
        telemetry = current_telemetry()
        prior_error = telemetry.error_code if telemetry else None
        sources: list[dict] = []

        raw_config = await self._read(c.CONFIG_COMMAND, "backup_config", authority, sources)
        key_known, key = _encryption_key(raw_config, sources[-1]["status"] == "complete")
        projector = Projector(known_secrets=self.known_secrets + ((key,) if key else ()),
                              key_known=key_known)
        del key
        config = project_config(projector, raw_config) if sources[-1]["status"] == "complete" else None
        del raw_config

        raw_info = await self._read(c.INFO_COMMAND, "backup_info", authority, sources)
        now = self.clock()
        info = project_backups(projector, raw_info, now) if sources[-1]["status"] == "complete" else None
        del raw_info

        if config is None and info is None:
            raise c.BackupInventoryError("sources_unavailable")
        for source in sources:
            if source["status"] != "complete":
                projector.omit("source_unavailable:" + source["source_id"])
        backups = info[0] if info is not None else []
        total = len(backups)
        digest = paging.set_digest(codec, [_backup_identity(b) for b in backups])
        offset = position.require_set(codec, digest, total)
        result = report.build(projector, now=now, limit=limit, offset=offset,
                              config=config, info=info, sources=sources)
        result["observed_at"] = report.iso(now)
        keys = list(result)
        order = set(keys[:keys.index("backups")])
        window = result.pop("backups")
        if offset:
            result = {key: result[key] for key in LATER_PAGE_KEYS}
        try:
            # Rows past the byte budget start the next page. A row too large
            # for any page is named in omitted_ids and is an omission.
            page = paging.fill_page(
                window, codec=codec, query=fingerprint, digest=digest, offset=offset,
                total=total, row_key="backups", identity="backup_id",
                budget=c.RESPONSE_BUDGET - PAGE_SLACK_CHARS - len(_compact(result)),
                legacy_count=False, legacy_truncated=False,
            )
            omitted = len(page.get("omitted_ids", ()))
        except GovernanceError as exc:
            if exc.details.get("reason") != "page_exceeds_response_limit":
                raise
            # Not even an empty page fits beside the report: list none, as
            # before paging, and say so.
            page = {"backups": [], "returned": 0, "total": total, "has_more": False,
                    "next_cursor": None, "page_limit_reason": None}
            omitted = len(window)
        if omitted:
            projector.omit("backups_not_listed_response_bytes", omitted)
        # The page keys take the listing's place, so a first page keeps
        # today's key order.
        result = {**{key: value for key, value in result.items() if key in order},
                  **page, **{key: value for key, value in result.items() if key not in order}}
        if not offset:
            result["summary"]["listed_count"] = page["returned"]
            result["summary"]["more_backups_not_listed"] = total - page["returned"]
        report.finish(projector, result)
        if telemetry:
            # A source failure inside a partial report is evidence in
            # ``sources``; it does not turn the response into a failure.
            telemetry.error_code = prior_error
            telemetry.result_status = "partial" if result["completeness"] != "complete" else "success"
            telemetry.completeness = result["completeness"]
            telemetry.audit_context.update(
                provider="engineering", upstream_calls=0, fallback="none",
                source_outcomes=[{"source_id": s["source_id"], "status": s["status"],
                                  "reason": s["reason"]} for s in sources],
                backup_count=total if info is not None else None,
            )
        return result


class BackupInventoryRuntime:
    """Explicit no-I/O application composition."""

    def __init__(self):
        self.service: BackupInventoryService | None = None

    def configure(self, client, core_runtime, settings):
        self.service = BackupInventoryService(
            client, core_runtime,
            known_secrets=(settings.access_secret, settings.ha_token),
        )

    def require(self) -> BackupInventoryService:
        if self.service is None:
            raise c.BackupInventoryError("authority_unavailable")
        return self.service


BACKUP_INVENTORY = BackupInventoryRuntime()
