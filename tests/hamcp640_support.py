"""HAMCP-640: synthetic Core transport for native dashboard tests.

Shared by the native dashboard tests and by the older dashboard tests that
used to drive a fake delegated provider. All values are synthetic; there is
no live Home Assistant and no network.
"""

from __future__ import annotations

import copy
import time
from datetime import datetime, timezone
from types import SimpleNamespace

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
SECRET = "synthetic-access-secret-640"
TOKEN = "synthetic-ha-token-640"
LIMIT = 100_000


def row(path, **values):
    base = {"id": path.replace("-", "_"), "url_path": path, "require_admin": False,
            "show_in_sidebar": True, "icon": "mdi:view-dashboard", "title": f"Synthetic {path}",
            "mode": "storage"}
    base.update(values)
    return base


def config(**values):
    base = {"title": "Synthetic", "views": [
        {"title": "Home", "path": "home", "cards": [{"type": "markdown", "content": "one"},
                                                    {"type": "entities", "entities": ["light.synthetic_lamp"]}]},
        {"title": "Away", "path": "away", "cards": []}]}
    base.update(values)
    return base


def _attempt():
    """Count one Home Assistant attempt, as the real client does."""

    from ha_mcp_engineering.request_context import current_telemetry

    telemetry = current_telemetry()
    if telemetry is not None:
        started = time.perf_counter()
        telemetry.begin_ha_attempt(started)
        telemetry.finish_ha_attempt(started)


class Socket:
    def __init__(self):
        self.calls: list = []
        self.listing = [row("synthetic-main"), row("synthetic-wall")]
        self.bodies: dict = {"synthetic-main": config(), "synthetic-wall": config(title="Wall"), None: config(title="Default")}
        self.list_error: BaseException | None = None
        self.body_error: BaseException | None = None
        self.outcomes: dict = {}

    async def command(self, payload):
        _attempt()
        self.calls.append(("command", copy.deepcopy(payload)))
        if self.list_error is not None:
            raise self.list_error
        return copy.deepcopy(self.listing)

    async def command_batch(self, payloads):
        _attempt()
        self.calls.append(("batch", copy.deepcopy(payloads)))
        if self.body_error is not None:
            raise self.body_error
        out = []
        for payload in payloads:
            target = payload.get("url_path")
            if target in self.outcomes:
                out.append(self.outcomes[target])
            elif target in self.bodies:
                out.append((True, copy.deepcopy(self.bodies[target])))
            else:
                out.append((False, "config_not_found"))
        return out


class Core:
    generation = 7
    current_observation = SimpleNamespace(version="2026.11.3")

    def route_status(self, requirements):
        return {"available": True, "disposition": "admitted", "reason_codes": [], "generation": self.generation}


def configure_native(provider, socket, *, yaml_reader=None):
    """Configure ``provider`` to read ``socket`` through a real CoreReadSession."""

    from ha_mcp_engineering.search.core_reads import CoreReadSession

    provider.configure(
        SimpleNamespace(access_secret=SECRET, ha_token=TOKEN),
        lambda reads: CoreReadSession(None, socket, Core(), reads, clock=lambda: NOW),
        yaml_reader=yaml_reader,
    )


def begin_core_request(request_id=None):
    """Open a request context with an authenticated caller; returns (telemetry, token)."""

    from ha_mcp_engineering.request_context import begin_request

    telemetry, token = begin_request(request_id) if request_id else begin_request()
    telemetry.caller_id = "synthetic_authenticated_caller"
    telemetry.core_dispatch_authorizer = lambda: True
    return telemetry, token


def fixture_socket():
    """The Core side of the older dashboard fixtures: one dashboard, ``fixture-dashboard``."""

    socket = Socket()
    socket.listing = [row("fixture-dashboard", id="fixture_dashboard", title="Fixture dashboard")]
    body = {"views": [{"title": "Fixture", "cards": [{"type": "entities"}]}]}
    socket.bodies = {"fixture-dashboard": body, None: copy.deepcopy(body)}
    return socket


def pinned_ha_span(milliseconds=0.125):
    """Fix the request's Home Assistant wall-clock span for a size-exact test.

    The span is final when the size estimate is taken, so a response is exactly
    as large as its estimate; but it is measured in real time, and its digit
    count varies between two reads of the same dashboard. A test that sizes a
    response in one read and checks the size in another pins it.
    """

    from unittest.mock import PropertyMock, patch

    from ha_mcp_engineering.request_context import RequestTelemetry

    return patch.object(RequestTelemetry, "ha_wall_clock_span_ms",
                        new_callable=PropertyMock, return_value=milliseconds)


class native_dashboard:
    """Run a block with the application's CORE_DASHBOARD reading ``socket``."""

    def __init__(self, socket=None, *, yaml_reader=None):
        self.socket = socket if socket is not None else fixture_socket()
        self.yaml_reader = yaml_reader

    def __enter__(self):
        from ha_mcp_engineering.providers.core_dashboard import CORE_DASHBOARD

        self._saved = (CORE_DASHBOARD._session_factory, CORE_DASHBOARD._known_secrets,
                       CORE_DASHBOARD._yaml_reader)
        configure_native(CORE_DASHBOARD, self.socket, yaml_reader=self.yaml_reader)
        return self.socket

    def __exit__(self, *exc):
        from ha_mcp_engineering.providers.core_dashboard import CORE_DASHBOARD

        (CORE_DASHBOARD._session_factory, CORE_DASHBOARD._known_secrets,
         CORE_DASHBOARD._yaml_reader) = self._saved
        return False
