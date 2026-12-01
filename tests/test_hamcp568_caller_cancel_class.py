"""A caller's cancellation stays a cancellation in every per-call MCP exchange (HAMCP-568).

The pinned SDK's task-group teardown can deliver a caller's cancel as an
exception group of transport errors (``ClosedResourceError``), so the
exception's shape cannot say whose cancel it was. The class is every
per-call ``streamablehttp_client`` exchange that runs in the caller's task:

- ``McpDashboardTransport._run`` (clients/mcp.py);
- ``_bounded_mcp_read`` (clients/dashboard_analysis.py);
- ``McpReadGatewayTransport._run_isolated`` (clients/upstream_read.py).

The retained read worker is not in the class: its cancellation comes from the
SDK reacting to a latched refusal or from a replacement, and the latch wins
there (tests/test_hamcp319_no_redirect_matrix.py).

Each exchange is driven with a stand-in for ``streamablehttp_client`` that
waits until cancelled and then raises the group the SDK raises. Offline: no
network, Docker or Home Assistant; every value is synthetic.
"""

import asyncio
import contextlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.clients import mcp as mcp_module
from ha_mcp_engineering.clients import upstream_read as upstream_module
from ha_mcp_engineering.clients.dashboard_analysis import CollectionBudget
from ha_mcp_engineering.clients.ha_mcp_endpoint import NoRedirectBinding
from ha_mcp_engineering.clients.mcp import DashboardTransportError, McpDashboardTransport
from ha_mcp_engineering.clients.upstream_read import McpReadGatewayTransport

URL = "http://synthetic.invalid/mcp"
ANALYSIS_ARGUMENTS = {"url_path": "synthetic", "list_only": False,
                      "force_reload": True, "include_screenshot": False}


def teardown_group():
    return BaseExceptionGroup("unhandled errors in a TaskGroup", [anyio.ClosedResourceError()])


class Window:
    """Stand-in for ``streamablehttp_client``: holds the exchange open and
    turns the cancellation that ends it into the SDK's teardown group.

    mode "caller": wait until the caller's task is cancelled.
    mode "asyncio"/"anyio": a deadline inside the exchange ends it and
    withdraws its own cancel request on exit.
    mode "immediate": raise the group with no cancel at all.

    on_enter, when given, runs as the window opens (for example, to latch
    the exchange's redirect refusal).
    """

    def __init__(self, mode="caller", on_enter=None):
        self.entered = asyncio.Event()
        self.mode = mode
        self.on_enter = on_enter

    @contextlib.asynccontextmanager
    async def __call__(self, *args, **kwargs):
        if self.on_enter is not None:
            self.on_enter()
        self.entered.set()
        if self.mode == "immediate":
            raise teardown_group()
        if self.mode == "asyncio":
            async with asyncio.timeout(0):
                await self.held()
        elif self.mode == "anyio":
            with anyio.fail_after(0):
                await self.held()
        else:
            await self.held()
        yield None  # pragma: no cover - the window never opens a session

    @staticmethod
    async def held():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise teardown_group() from None


@contextlib.contextmanager
def recorded_bindings():
    """Record every NoRedirectBinding the exchange creates."""

    made = []
    original = NoRedirectBinding.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        made.append(self)

    with patch.object(NoRedirectBinding, "__init__", init):
        yield made


class Exchange:
    """One member of the class: how to call it, where it binds the client and
    where it looks up the guard's helper."""

    def __init__(self, name, module, patch_target, call):
        self.name, self.module, self.patch_target, self.call = name, module, patch_target, call


async def _dashboard_discover():
    transport = McpDashboardTransport(URL, timeout_seconds=60, client_version="synthetic")
    return await transport.discover()


async def _analysis_read():
    transport = McpDashboardTransport(URL, timeout_seconds=60, client_version="synthetic")

    def validate(handshake):  # pragma: no cover - never reached
        raise AssertionError("no handshake in the window")

    return await transport.execute_analysis_read(
        dict(ANALYSIS_ARGUMENTS), validate, authorize=lambda: None, budget=CollectionBudget())


async def _isolated_discover():
    transport = McpReadGatewayTransport(URL, timeout_seconds=60, client_version="synthetic")
    return await transport.discover()


EXCHANGES = (
    Exchange("mcp._run", mcp_module, "ha_mcp_engineering.clients.mcp.streamablehttp_client",
             _dashboard_discover),
    # Both names are imported inside the function at call time: the SDK
    # client from its own module and the helper from clients/mcp.py.
    Exchange("dashboard_analysis._bounded_mcp_read", mcp_module,
             "mcp.client.streamable_http.streamablehttp_client", _analysis_read),
    Exchange("upstream_read._run_isolated", upstream_module,
             "ha_mcp_engineering.clients.upstream_read.streamablehttp_client", _isolated_discover),
)


class CallerCancelClassTests(unittest.IsolatedAsyncioTestCase):
    async def outcome(self, exchange, window, *, cancel=True, outer_deadline=False):
        """Return the exception the exchange raised (None if it returned)."""

        scope = None

        async def run():
            nonlocal scope
            if not outer_deadline:
                return await exchange.call()
            async with asyncio.timeout(None) as scope:
                return await exchange.call()

        with patch(exchange.patch_target, window):
            task = asyncio.create_task(run())
            try:
                async with asyncio.timeout(10):
                    await window.entered.wait()
                if cancel:
                    task.cancel()
                if outer_deadline:
                    # Expire the caller's deadline only once the exchange is
                    # held in the window, so no timing alignment is involved.
                    scope.reschedule(asyncio.get_running_loop().time())
                async with asyncio.timeout(10):
                    await asyncio.wait([task])
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if task.cancelled():
            return asyncio.CancelledError()
        return task.exception()

    async def test_caller_cancel_in_teardown_window_stays_cancellation(self):
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                outcome = await self.outcome(exchange, Window())
                self.assertIsInstance(outcome, asyncio.CancelledError)

    async def test_caller_deadline_in_teardown_window_is_a_timeout(self):
        # The caller's own deadline cancels the caller's task; its scope then
        # turns the propagated cancellation into TimeoutError.
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                outcome = await self.outcome(exchange, Window(), cancel=False, outer_deadline=True)
                self.assertIsInstance(outcome, TimeoutError)

    async def test_exchange_deadline_is_not_turned_into_cancellation(self):
        # A deadline inside the exchange withdraws its own cancel request, so
        # its teardown group stays a classified transport failure.
        for exchange in EXCHANGES:
            for kind in ("asyncio", "anyio"):
                with self.subTest(exchange=exchange.name, deadline=kind):
                    outcome = await self.outcome(exchange, Window(kind), cancel=False)
                    self.assertIsInstance(outcome, DashboardTransportError)
                    self.assertNotIsInstance(outcome, asyncio.CancelledError)

    async def test_teardown_group_without_any_cancel_stays_transport_failure(self):
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                outcome = await self.outcome(exchange, Window("immediate"), cancel=False)
                self.assertIsInstance(outcome, DashboardTransportError)

    async def latched_outcome(self, exchange, mode, *, cancel):
        """The exchange's redirect refusal is latched as the window opens."""

        with recorded_bindings() as made:
            outcome = await self.outcome(exchange, Window(mode, on_enter=lambda: made[-1].refuse_redirect()),
                                         cancel=cancel)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].latched)
        return outcome

    async def test_caller_cancel_is_ahead_of_a_latched_refusal(self):
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                outcome = await self.latched_outcome(exchange, "caller", cancel=True)
                self.assertIsInstance(outcome, asyncio.CancelledError)

    async def test_a_latched_refusal_is_ahead_of_an_exchange_deadline(self):
        # Control for the test above: with no caller cancel, the latch wins.
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                outcome = await self.latched_outcome(exchange, "asyncio", cancel=False)
                self.assertIsInstance(outcome, DashboardTransportError)
                self.assertEqual(outcome.category, "upstream_redirect_refused")


class CallerCancelMutantTests(unittest.IsolatedAsyncioTestCase):
    """Each guard goes red when its check is removed or always fires."""

    outcome = CallerCancelClassTests.outcome

    async def test_each_guard_is_load_bearing(self):
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                with patch.object(exchange.module, "_caller_cancel_requested", lambda: False):
                    outcome = await self.outcome(exchange, Window())
                self.assertIsInstance(outcome, DashboardTransportError)

    async def test_a_guard_that_ignores_withdrawn_requests_fails_the_deadline_test(self):
        for exchange in EXCHANGES:
            with self.subTest(exchange=exchange.name):
                with patch.object(exchange.module, "_caller_cancel_requested", lambda: True):
                    outcome = await self.outcome(exchange, Window("asyncio"),
                                                 cancel=False)
                self.assertIsInstance(outcome, asyncio.CancelledError)

    def test_helper_counts_only_outstanding_requests(self):
        async def probe():
            task = asyncio.current_task()
            before = mcp_module._caller_cancel_requested()
            task.cancel()
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                pass
            requested = mcp_module._caller_cancel_requested()
            task.uncancel()
            withdrawn = mcp_module._caller_cancel_requested()
            return before, requested, withdrawn

        self.assertEqual(asyncio.run(probe()), (False, True, False))
        # Outside a running loop no caller task can own a cancel.
        self.assertFalse(mcp_module._caller_cancel_requested())

    def test_modules_share_one_helper(self):
        self.assertIs(upstream_module._caller_cancel_requested, mcp_module._caller_cancel_requested)


if __name__ == "__main__":
    unittest.main()
