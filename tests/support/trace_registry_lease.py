"""The Core lease a config-id trace read takes for its one registry list (HAMCP-632).

``list_automation_traces`` and ``get_automation_trace`` name the automation for
a config id with one ``config/entity_registry/list``, sent only under
``core.non_device_registry_read`` (Cursor r1 R1-H1). A test that expects the
registry list installs this lease; one that does not install it sees no list
and ``entity_registry_unavailable``. Synthetic only.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch


class RegistryLease:
    """A stand-in for ``CORE_READMISSION``: admit, consume and revalidate can refuse."""

    def __init__(self, admit=True, consume=True, revalidate=None):
        self.admit, self.consume_ok, self.revalidations = admit, consume, revalidate
        self.calls = []

    def steps(self):
        return [call[0] for call in self.calls]

    def acquire(self, capabilities):
        self.calls.append(("acquire", capabilities))
        return "synthetic-authority" if self.admit else None

    def consume(self, authority):
        self.calls.append(("consume", authority))
        return "synthetic-commits" if self.consume_ok else None

    def revalidate(self, authority, commits):
        if self.revalidations is None:
            return True
        return self.revalidations.pop(0) if self.revalidations else False

    def release(self, authority):
        self.calls.append(("release", authority))

    def finish(self, commits):
        self.calls.append(("finish", commits))


def admitting_lease(lease=None):
    """The patch that installs ``lease`` (by default an admitting one) for the trace tools."""

    from ha_mcp_engineering.tools import compatibility

    return patch.object(compatibility, "CORE_READMISSION", new=lease if lease is not None else RegistryLease())


@contextmanager
def trace_request(lease=None):
    """A request context with telemetry plus the lease: what a gateway call has."""

    from ha_mcp_engineering.request_context import begin_request, end_request

    _, token = begin_request("synthetic-hamcp632")
    try:
        with admitting_lease(lease):
            yield
    finally:
        end_request(token)
