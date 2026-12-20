"""HAMCP-644 R1 / D27: the restart send time is the frame-written time.

``mark_provider_send`` fires before the client connects, so a connection that
fails before the command frame is written would still leave a send time.  The
frame-written signal fires once, immediately after the websocket client writes
the command frame, and the native Home Assistant restart records its send time
from that signal alone.  Offline: a fake websocket session stands in for Core.
"""
import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.clients.websocket import (  # noqa: E402
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    _EvidenceCapturingLifecycleGateway,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    end_request,
    mark_provider_frame_written,
    mark_provider_send,
    observe_provider_frame,
    observe_provider_send,
)


def settings():
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="frame-test-token",
        access_secret="frame-test-access-secret",
        port=8100,
        audit_path="audit.jsonl",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        ha_timeout_seconds=1,
    )


class FakeWebSocket:
    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def receive_json(self):
        value = self.messages.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value

    async def send_json(self, value):
        self.sent.append(value)


class FakeSession:
    def __init__(self, websocket=None, connection_error=None):
        self.websocket = websocket
        self.connection_error = connection_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def ws_connect(self, _url, **_kwargs):
        if self.connection_error:
            raise self.connection_error
        return self.websocket


RESTART = {"type": "call_service", "domain": "homeassistant",
           "service": "restart"}


class FrameSignalTests(unittest.TestCase):
    def test_the_mark_is_a_no_op_without_an_observer(self):
        mark_provider_frame_written()

    def test_the_observer_sees_the_mark_only_inside_its_context(self):
        seen = []
        with observe_provider_frame(lambda: seen.append("frame")):
            mark_provider_frame_written()
        mark_provider_frame_written()
        self.assertEqual(seen, ["frame"])

    def test_the_frame_and_send_signals_are_independent(self):
        sends, frames = [], []
        with observe_provider_send(lambda: sends.append(1)):
            with observe_provider_frame(lambda: frames.append(1)):
                mark_provider_send()
                self.assertEqual((sends, frames), ([1], []))
                mark_provider_frame_written()
        self.assertEqual((sends, frames), ([1], [1]))


class ClientFrameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _telemetry, self.token = begin_request("frame-written-request-1")
        self.client = HomeAssistantWebSocketClient(settings())
        self.frames = []

    async def asyncTearDown(self):
        end_request(self.token)

    async def run_command(self, session):
        # The mark records how many frames were already written when it fired.
        written = lambda: len(getattr(session.websocket, "sent", ()))  # noqa: E731
        with patch(
            "ha_mcp_engineering.clients.websocket.aiohttp.ClientSession",
            return_value=session,
        ), observe_provider_frame(lambda: self.frames.append(written())):
            return await self.client.command(RESTART)

    async def test_the_mark_fires_once_after_the_command_frame_is_written(self):
        websocket = FakeWebSocket([
            {"type": "auth_required"}, {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": True, "result": None},
        ])
        await self.run_command(FakeSession(websocket))
        # Fired after both the auth frame and the command frame were written.
        self.assertEqual(self.frames, [2])
        self.assertEqual(websocket.sent[-1], {"id": 1, **RESTART})

    async def test_a_connection_failure_before_the_frame_marks_nothing(self):
        for error in (
            OSError("refused"),
            asyncio.TimeoutError(),
        ):
            with self.subTest(error=error):
                self.frames.clear()
                with self.assertRaises(
                    (HomeAssistantUnavailableError, HomeAssistantTimeoutError)
                ):
                    await self.run_command(
                        FakeSession(connection_error=error)
                    )
                self.assertEqual(self.frames, [])

    async def test_a_handshake_failure_before_the_frame_marks_nothing(self):
        websocket = FakeWebSocket([
            {"type": "auth_required"}, {"type": "auth_invalid"},
        ])
        with self.assertRaises(AuthorizationError) as raised:
            await self.run_command(FakeSession(websocket))
        self.assertIs(raised.exception.call_not_sent, True)
        self.assertEqual(self.frames, [])
        self.assertEqual(websocket.sent, [
            {"type": "auth", "access_token": "frame-test-token"},
        ])

    async def test_a_dropped_socket_after_the_frame_keeps_the_mark(self):
        # Core restarts and closes the socket without answering: the frame was
        # written, so the send time exists although no response ever arrived.
        websocket = FakeWebSocket([
            {"type": "auth_required"}, {"type": "auth_ok"},
            TypeError("closed"),
        ])
        with self.assertRaises(TypeError):
            await self.run_command(FakeSession(websocket))
        self.assertEqual(self.frames, [2])


class RuntimeGatewayTests(unittest.IsolatedAsyncioTestCase):
    """The runtime records the restart's send time from the frame mark."""

    def gateway(self, delegate):
        self.events = []
        return _EvidenceCapturingLifecycleGateway(
            delegate,
            lambda **_kw: None,
            lambda event: self.events.append(event),
            lambda: self.events.append("send_recorded"),
        )

    @staticmethod
    async def noop():
        return None

    async def test_a_boundary_without_a_frame_records_no_send_time(self):
        class Delegate:
            async def dispatch_home_assistant_restart(self, *, before_dispatch):
                await before_dispatch()  # the connection then fails
                raise HomeAssistantUnavailableError()

        gateway = self.gateway(Delegate())
        with self.assertRaises(HomeAssistantUnavailableError):
            await gateway.dispatch_home_assistant_restart(
                before_dispatch=self.noop
            )
        self.assertNotIn("send_recorded", self.events)
        self.assertIn("provider_invocation_started", self.events)

    async def test_the_frame_mark_records_the_send_time_once(self):
        class Delegate:
            async def dispatch_home_assistant_restart(self, *, before_dispatch):
                await before_dispatch()
                mark_provider_frame_written()
                raise HomeAssistantTimeoutError()  # Core never answers

        gateway = self.gateway(Delegate())
        with self.assertRaises(HomeAssistantTimeoutError):
            await gateway.dispatch_home_assistant_restart(
                before_dispatch=self.noop
            )
        self.assertEqual(self.events.count("send_recorded"), 1)

    async def test_a_response_less_success_keeps_the_send_time(self):
        class Delegate:
            async def dispatch_home_assistant_restart(self, *, before_dispatch):
                await before_dispatch()
                mark_provider_frame_written()
                return {"status": "dispatched"}

        gateway = self.gateway(Delegate())
        await gateway.dispatch_home_assistant_restart(
            before_dispatch=self.noop
        )
        self.assertEqual(self.events.count("send_recorded"), 1)

    async def test_the_send_time_follows_the_frame_not_the_boundary(self):
        order = []

        class Delegate:
            async def dispatch_home_assistant_restart(self, *, before_dispatch):
                await before_dispatch()
                order.append("boundary_done")
                mark_provider_frame_written()
                return {}

        gateway = _EvidenceCapturingLifecycleGateway(
            Delegate(), lambda **_kw: None, lambda _event: None,
            lambda: order.append("send_recorded"),
        )
        await gateway.dispatch_home_assistant_restart(before_dispatch=self.noop)
        self.assertEqual(order, ["boundary_done", "send_recorded"])

    async def test_other_dispatches_still_record_at_the_boundary(self):
        class Delegate:
            async def dispatch_addon_restart(self, slug, *, before_dispatch, **_kwargs):
                await before_dispatch()
                raise HomeAssistantUnavailableError()

            async def dispatch_reload(self, target, *, before_dispatch):
                await before_dispatch()
                raise HomeAssistantUnavailableError()

        gateway = self.gateway(Delegate())
        for call in (
            lambda: gateway.dispatch_addon_restart(
                "core_x", before_dispatch=self.noop
            ),
            lambda: gateway.dispatch_reload("automation", before_dispatch=self.noop),
        ):
            self.events.clear()
            with self.assertRaises(HomeAssistantUnavailableError):
                await call()
            self.assertEqual(self.events.count("send_recorded"), 1)


if __name__ == "__main__":
    unittest.main()
