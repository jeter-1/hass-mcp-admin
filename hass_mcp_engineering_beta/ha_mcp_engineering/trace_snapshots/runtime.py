"""Explicit trace snapshot composition; no import-time I/O or polling."""

from pathlib import Path

from .contracts import TraceSnapshotError
from .poller import TraceWatchPoller
from .service import TraceSnapshotService


class TraceSnapshotRuntime:
    def __init__(self):
        self.service = None
        self.poller = None

    def configure(self, settings, core_runtime, *, audit, command, watch_session=None):
        self.service = TraceSnapshotService(
            Path(settings.governance_path), command, core_runtime, audit,
            known_secrets=(settings.access_secret, settings.ha_token))
        # HAMCP-431: the poller's held connection; manual captures keep
        # ``command`` (one connection per frame).
        self.poller = TraceWatchPoller(self.service, core_runtime, session=watch_session)

    def attach_notifier(self, notifier):
        """HAMCP-610: the advisory push for expiring and lapsed watches."""

        if self.service is not None:
            self.service.notifier = notifier

    def trace_notice(self):
        """HAMCP-610 (N1): the watch notice for a trace-family reply, or ``None``."""

        try:
            return None if self.service is None else self.service.trace_notice()
        except Exception:
            return None

    def require(self):
        if self.service is None:
            raise TraceSnapshotError("authority_unavailable")
        return self.service

    def start_poller(self):
        return self.poller.start() if self.poller is not None else None

    async def shutdown(self):
        if self.poller is not None:
            await self.poller.shutdown()

    def health(self):
        if self.service is None:
            return {"configured": False}
        health = {"configured": True, "paused": self.service.paused,
                  "ticks": self.poller.ticks, "failed_ticks": self.poller.failed_ticks,
                  # HAMCP-781: a poller that ended is not hidden behind its last counts.
                  "poller_running": getattr(self.poller, "running", False) is True,
                  "catch_up_failures": getattr(self.poller, "catch_up_failures", 0)}
        session = getattr(self.poller, "session", None)
        if session is not None:
            health["session"] = session.health()
        return health

    def watch_state(self, automation_id):
        """HAMCP-611 (R2): in-memory watch state; ``None`` when it cannot be said."""

        try:
            return None if self.service is None else self.service.watch_state(automation_id)
        except Exception:
            return None

    def watch_health(self):
        """HAMCP-296 ``get_server_health`` block; a failure degrades only this block."""

        try:
            if self.service is None:
                return {"configured": False, "status": "not_configured"}
            return {**self.health(), **self.service.watch_health()}
        except Exception:
            return {"configured": True, "status": "unavailable"}


TRACE_SNAPSHOTS = TraceSnapshotRuntime()
