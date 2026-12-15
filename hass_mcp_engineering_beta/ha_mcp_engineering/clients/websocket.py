"""Observable Home Assistant WebSocket transport with safe error mapping."""

import asyncio
import contextlib
import json
import re
import time
from typing import Any

import aiohttp

from ..configuration import Settings
from ..entity_ids import STRICT_ENTITY_ID
from ..errors import (
    AuthorizationError,
    EngineeringServerError,
    ErrorCode,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..observability import METRICS
from ..request_context import current_telemetry, mark_provider_frame_written
from .single_read import SINGLE_READ, MAX_READ_BYTES, session_options

# HAMCP-209: the only commands a pipelined batch may carry. Each is an
# in-memory read of one loaded automation or (HAMCP-212) one loaded script,
# or (HAMCP-132) the loaded recorder filter answer for one entity, the
# recorder runtime status, or the related-item search for one entity. The
# one exception (HAMCP-447) is ``lovelace/config``, one dashboard's stored
# configuration, in two shapes only: ``{type}`` for the default dashboard and
# ``{type, url_path}`` for one dashboard, its path checked against
# ``governance/dashboard_metadata.py`` ``URL_PATH_PATTERN``; ``force`` is
# never admitted. Core loads a storage dashboard from its store on the first
# read, and native search never sends one for a YAML dashboard
# (``search/dashboards.py``). Anything else is refused before dispatch.
# HAMCP-641: the governed dashboard save is the only command whose frame is
# re-authorized after authentication and whose Core error code is preserved.
# Every other command keeps its frame sequence and its error mapping.
GOVERNED_SAVE_COMMAND = "lovelace/config/save"
GOVERNED_SAVE_ERROR_CODES = frozenset({"config_not_found", "invalid_format", "error"})
BATCH_WINDOW = 16
# Two commands per source, bounded by the 1,000 automation and 1,000 script
# candidate limits of the dependency provider.
MAX_BATCH_COMMANDS = 4_096
_BATCH_COMMAND_KEYS = {
    "automation/config": frozenset({"type", "entity_id"}),
    "script/config": frozenset({"type", "entity_id"}),
    "search/related": frozenset({"type", "item_type", "item_id"}),
    "recorder/entity_options/get": frozenset({"type", "entity_id"}),
    "recorder/info": frozenset({"type"}),
    "lovelace/config": (frozenset({"type"}), frozenset({"type", "url_path"})),
}
_AUTOMATION_ENTITY = re.compile(r"automation\.[a-z0-9_]{1,245}\Z", re.ASCII)
_SCRIPT_ENTITY = re.compile(r"script\.[a-z0-9_]{1,121}\Z", re.ASCII)
_BATCH_IDENTITY = {
    "automation/config": _AUTOMATION_ENTITY,
    "script/config": _SCRIPT_ENTITY,
    "recorder/entity_options/get": STRICT_ENTITY_ID,
}
_SEARCH_IDENTITY = {
    "automation": _AUTOMATION_ENTITY,
    "script": _SCRIPT_ENTITY,
    "entity": STRICT_ENTITY_ID,
}


def batch_command_allowed(payload: Any) -> bool:
    """Admit only the fixed loaded-configuration and recorder read shapes."""

    if type(payload) is not dict:
        return False
    command_type = payload.get("type")
    keys = _BATCH_COMMAND_KEYS.get(command_type) if isinstance(command_type, str) else None
    if keys is None or frozenset(payload) not in (keys if type(keys) is tuple else (keys,)):
        return False
    if command_type == "recorder/info":
        return True
    if command_type == "lovelace/config":
        if "url_path" not in payload:
            return True
        # Imported here: ``governance.runtime`` imports this module.
        from ..governance.dashboard_metadata import URL_PATH_PATTERN

        url_path = payload["url_path"]
        return isinstance(url_path, str) and URL_PATH_PATTERN.fullmatch(url_path) is not None
    if command_type == "search/related":
        item_type = payload.get("item_type")
        pattern = _SEARCH_IDENTITY.get(item_type) if isinstance(item_type, str) else None
        identity = payload.get("item_id")
    else:
        pattern = _BATCH_IDENTITY[command_type]
        identity = payload.get("entity_id")
    return pattern is not None and isinstance(identity, str) and pattern.fullmatch(identity) is not None


# HAMCP-591 B4 (release 2.14.0 decision sheet, approved): the one bounded
# subscription, ``system_health/info``. Core 2026.11.3
# ``components/system_health/__init__.py`` ``handle_info`` sends a result,
# an ``initial`` event, one ``update`` event per pending value, then
# ``finish``; each pending value has its own 5 s timeout there. Core ends the
# subscription when the connection closes, so the client never sends an
# unsubscribe: it closes. Core coalesces messages only after a client sends
# ``supported_features`` (``websocket_api/http.py``), which this client never
# does, so every message is its own frame.
SYSTEM_HEALTH_COMMAND = "system_health/info"
SYSTEM_HEALTH_SECONDS = 10.0
SYSTEM_HEALTH_AUTH_BYTES = 4_096
SYSTEM_HEALTH_FRAME_BYTES = 262_144
SYSTEM_HEALTH_BYTES = 1_048_576
SYSTEM_HEALTH_FRAMES = 256  # every frame, the two auth frames included
_EVENT_KEYS = frozenset({"id", "type", "event"})
# HAMCP-646: the bounded ``render_template`` subscription (listeners).
TEMPLATE_RENDER_COMMAND = "render_template"
TEMPLATE_RENDER_SECONDS = 3.0
TEMPLATE_RENDER_MAX_SECONDS = 10.0
TEMPLATE_RENDER_FRAMES = 32  # every frame, the two auth frames included
_TEMPLATE_LISTENER_FLAGS = ("all", "time")
_TEMPLATE_LISTENER_LISTS = ("domains", "entities")
# HAMCP-710 (B10): the evaluation read (variables, strict, a caller timeout and
# Core's warning and error text). Core's own ``timeout`` is a float with no cap
# (websocket_api/commands.py:855); ha-mcp 9.2.0 bounds it to 1..60 seconds.
TEMPLATE_EVALUATE_MAX_SECONDS = 60.0
TEMPLATE_EVALUATE_FRAMES = 64  # every frame, the two auth frames included
TEMPLATE_REPORT_MESSAGES = 16  # warnings kept; more set ``report_truncated``
# Per message; the tool cuts longer text and flags it, only after screening
# the whole text (R714-01). The client carries Core's text whole, frame-bounded.
TEMPLATE_REPORT_TEXT_CHARS = 1_024
# Core 2026.12.2 websocket_api/commands.py:897-901, the preflight refusal text.
TEMPLATE_EXECUTION_TIMEOUT_PREFIX = "Exceeded maximum execution time of "
# HAMCP-710 (B10): the admin-only condition test (commands.py:1207-1269).
CONDITION_TEST_COMMAND = "test_condition"
CONDITION_TEST_ERROR_CODES = frozenset({"invalid_format", "home_assistant_error", "unknown_command"})
# R714-01: the attribute that holds Core's whole refusal message on a
# condition-test ``HomeAssistantApiError``. It is never in ``details``; the
# caller screens it for every known secret before any cut and publishes only
# that result.
CONDITION_REFUSAL_MESSAGE = "condition_refusal_message"
# HAMCP-747 (2.18 A1): the Thread radio reads of ``get_system_health``. A
# refused radio command keeps one bounded Core code, never a message:
# ``unknown_command`` (the integration is not loaded, so its command is not
# registered), ``not_loaded`` and ``otbr_info_failed`` (Core 2026.12.2
# ``otbr/websocket_api.py``).
RADIO_COMMANDS = frozenset({"thread/list_datasets", "otbr/info"})
RADIO_ERROR_CODES = frozenset({"unknown_command", "not_loaded", "otbr_info_failed"})
# The bounded ``thread/discover_routers`` subscription (Core 2026.12.2
# ``thread/websocket_api.py``): Core starts an mDNS ``_meshcop._udp`` browse
# and sends a ``router_discovered`` event per border router and a
# ``router_removed`` event when one goes; events may come before the result.
# mDNS has no finished event, so the read is a window (ruling E2): at most
# ``THREAD_ROUTERS_SECONDS`` from the send, ending after
# ``THREAD_ROUTERS_QUIET`` seconds without an event once a router is seen.
# Core stops the browse when the connection closes; the client never sends an
# unsubscribe.
THREAD_ROUTERS_COMMAND = "thread/discover_routers"
THREAD_ROUTERS_SECONDS = 4.0
THREAD_ROUTERS_QUIET = 1.5
THREAD_ROUTERS_CONNECT = 2.0  # connect and authenticate, before the window
THREAD_ROUTERS_FRAMES = 256  # every frame, the two auth frames included
THREAD_ROUTERS_FRAME_BYTES = 65_536
THREAD_ROUTERS_BYTES = 1_048_576
THREAD_ROUTERS_MAX = 64  # distinct routers; one more ends the read, truncated
_ROUTER_EVENT_KINDS = {"router_discovered": frozenset({"type", "key", "data"}),
                       "router_removed": frozenset({"type", "key"})}
# HAMCP-747 (2.18 A2): ``matter/network_topology`` (Core 2026.12.2
# ``matter/api.py``, admin only), Matter Server's cached graph: ``refresh`` is
# always false. A large house's graph passes ``command``'s 1 MiB read cap, so
# the read has its own connection, the HAMCP-231 frame cap and timeout, and
# parses the frame off the event loop. ``unknown_command`` (the integration is
# not loaded) and ``not_supported`` (a Matter Server schema below 13) keep
# their code; any other refusal is malformed.
MATTER_TOPOLOGY_COMMAND = "matter/network_topology"
MATTER_TOPOLOGY_FRAME_BYTES = 8_388_608
MATTER_TOPOLOGY_SECONDS = 30.0
MATTER_TOPOLOGY_ERROR_CODES = frozenset({"unknown_command", "not_supported"})
# HAMCP-675 (2.18 A3): ``zwave_js/network_status`` (Core 2026.12.2
# ``zwave_js/api.py`` ``websocket_network_status``, admin only; the entry is
# resolved by ``async_get_entry``: ``not_found``, ``not_loaded``) and
# ``zha/devices`` (``zha/websocket_api.py`` ``websocket_get_devices``, admin
# only), each on its own bounded connection as ``read_matter_topology``.
# ``unknown_command`` is the command missing; ``unknown_error`` is Core's
# wrapper for an exception raised by the handler (a driver or gateway fault).
ZWAVE_NETWORK_COMMAND = "zwave_js/network_status"
ZWAVE_NETWORK_FRAME_BYTES = 4_194_304
ZWAVE_NETWORK_SECONDS = 30.0
ZWAVE_NETWORK_ERROR_CODES = frozenset({"unknown_command", "not_found", "not_loaded", "unknown_error"})
ZHA_DEVICES_COMMAND = "zha/devices"
ZHA_DEVICES_FRAME_BYTES = 8_388_608
ZHA_DEVICES_SECONDS = 30.0
ZHA_DEVICES_ERROR_CODES = frozenset({"unknown_command", "unknown_error"})
# The config entry id grammar (``search/core_contracts.CONFIG_ENTRY_ID``; a
# test binds the two).
CONFIG_ENTRY_ID = re.compile(r"[0-9A-Za-z]{1,64}\Z")


# HAMCP-646: marks the ``HomeAssistantUnavailableError`` raised when the request's
# dispatch authority ended during a template read. Every other handler sees an
# unavailable error; a caller that keeps a reply when the transport is merely
# unavailable must not keep it when authority is gone, so it checks this flag
# first and propagates. An attribute, not a class: the package's exception
# classes are a closed, pinned set (HAMCP-570).
DISPATCH_AUTHORITY_LOST = "dispatch_authority_lost"


@contextlib.asynccontextmanager
async def _closing_within(connecting, bound):
    """HAMCP-646: an open WebSocket whose close, the close-frame write included, takes ``bound``.

    aiohttp applies ``ws_close`` only to reading the peer's close reply; the write
    of the close frame before it has no timeout and can wait on a peer that stopped
    reading. After an outer ``asyncio.timeout`` has fired nothing else bounds it.
    """

    websocket = await connecting
    try:
        yield websocket
    finally:
        try:
            await asyncio.wait_for(websocket.close(), bound)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, TimeoutError, RuntimeError):
            pass  # the transport is released either way; nothing here may outlast the bound


class HomeAssistantWebSocketClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    @staticmethod
    def _category(payload: dict) -> str:
        command_type = payload.get("type")
        return str(command_type)[:128] if command_type else "websocket"

    @staticmethod
    def _error_details(
        category: str,
        *,
        status: int | None = None,
        provider_response_received: bool = False,
    ) -> dict:
        details = {"method": "WEBSOCKET", "endpoint_category": category}
        if status is not None:
            details["status"] = status
        if provider_response_received:
            details["provider_response_received"] = True
        return details

    def _record(self, started: float, category: str, *, timeout: bool = False) -> None:
        finished = time.perf_counter()
        duration = round((finished - started) * 1000, 3)
        METRICS.record_ha(duration, timeout=timeout)
        telemetry = current_telemetry()
        if telemetry:
            telemetry.ha_duration_ms += duration
            telemetry.finish_ha_attempt(finished)
            telemetry.timeout_occurred = telemetry.timeout_occurred or timeout
            telemetry.endpoint_categories.add(category)

    @staticmethod
    def _set_error(code: ErrorCode) -> None:
        telemetry = current_telemetry()
        if telemetry:
            telemetry.error_code = code.value

    async def read_alarmo_inspection(
        self, kind, *, core_version: str, remaining_seconds: float,
        remaining_bytes: int, entity_ids: tuple[str, ...] | None = None,
    ) -> tuple[Any, int]:
        """One closed, bounded read. No retry, redirects, subscription or fallback."""
        import json
        import math

        from ..integration_inspection.contracts import (
            AUTH_BYTES, COMMAND_SECONDS, FRAME_BYTES, MAX_FRAMES, command_payload,
        )
        from ..integration_inspection.models import InspectionError

        payload = command_payload(kind, entity_ids)
        if (not math.isfinite(remaining_seconds) or remaining_seconds <= 0
                or type(remaining_bytes) is not int or remaining_bytes <= 0):
            raise InspectionError("timeout" if remaining_seconds <= 0 else "response_bytes")
        deadline = min(COMMAND_SECONDS, remaining_seconds)
        # Reserve both bounded auth frames before choosing the result limit.
        # Exactly three frames are accepted; unsolicited events are rejected.
        if remaining_bytes <= 2 * AUTH_BYTES:
            raise InspectionError("response_bytes")
        frame_limit = min(FRAME_BYTES, remaining_bytes - 2 * AUTH_BYTES)
        telemetry = current_telemetry()

        def authorized():
            if (telemetry is None or telemetry.core_dispatch_authorizer is None
                    or not telemetry.authorize_core_dispatch()):
                raise InspectionError("authority_unavailable")

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise InspectionError("malformed_response")
                result[key] = value
            return result

        def finite(value):
            raise InspectionError("malformed_response")

        def float_value(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise InspectionError("malformed_response")
            return parsed

        async def no_retry(request, handler):
            try:
                return await handler(request)
            except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError):
                raise InspectionError("source_unavailable") from None

        async def reject_redirect(*_args):
            raise InspectionError("source_unavailable")

        authorized()
        started = time.perf_counter()
        telemetry.begin_ha_attempt(started)
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        consumed = 0
        frames = 0
        timed_out = False
        try:
            async with asyncio.timeout(deadline):
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=deadline), trust_env=False,
                    auto_decompress=False, middlewares=(no_retry,), trace_configs=[trace],
                ) as session:
                    async with session.ws_connect(
                        # aiohttp rejects at >= max_msg_size; keep the public
                        # byte ceiling inclusive and check it before decoding.
                        self.settings.websocket_url, max_msg_size=frame_limit + 1,
                        autoping=False, compress=0,
                        timeout=aiohttp.ClientWSTimeout(ws_receive=deadline, ws_close=min(1, deadline)),
                    ) as websocket:
                        async def receive(*, auth=False):
                            nonlocal frames, consumed
                            frames += 1
                            if frames > MAX_FRAMES:
                                raise InspectionError("malformed_response")
                            frame = await websocket.receive()
                            if (frame.type == aiohttp.WSMsgType.ERROR
                                    and isinstance(frame.data, aiohttp.WebSocketError)
                                    and frame.data.code == aiohttp.WSCloseCode.MESSAGE_TOO_BIG):
                                raise InspectionError("response_bytes")
                            if frame.type != aiohttp.WSMsgType.TEXT:
                                raise InspectionError("malformed_response")
                            size = len(frame.data.encode("utf-8"))
                            consumed += size
                            if size > (min(AUTH_BYTES, frame_limit) if auth else frame_limit) or consumed > remaining_bytes:
                                raise InspectionError("response_bytes")
                            try:
                                data = json.loads(frame.data, object_pairs_hook=pairs, parse_constant=finite, parse_float=float_value)
                            except (ValueError, TypeError, RecursionError):
                                raise InspectionError("malformed_response") from None
                            if type(data) is not dict:
                                raise InspectionError("malformed_response")
                            return data

                        greeting = await receive(auth=True)
                        if greeting.get("type") != "auth_required":
                            raise InspectionError("malformed_response")
                        await websocket.send_json({"type": "auth", "access_token": self.settings.ha_token})
                        auth = await receive(auth=True)
                        if auth.get("type") != "auth_ok":
                            raise InspectionError("access_denied", authority_lost=True)
                        if auth.get("ha_version") != core_version:
                            raise InspectionError("identity_drift")
                        authorized()
                        await websocket.send_json({"id": 1, **payload})
                        message = await receive()
                        if (message.get("type") != "result" or type(message.get("id")) is not int
                                or message["id"] != 1 or type(message.get("success")) is not bool):
                            raise InspectionError("malformed_response")
                        if message["success"] is False:
                            error = message.get("error")
                            code = error.get("code") if type(error) is dict else None
                            reason = ("access_denied" if code in ("unauthorized", "forbidden") else
                                      "command_unsupported" if code == "unknown_command" else
                                      "integration_not_installed" if code == "not_found" else "source_unavailable")
                            raise InspectionError(reason)
                        if "result" not in message or "error" in message:
                            raise InspectionError("malformed_response")
                        authorized()
                        return message["result"], consumed
        except InspectionError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            timed_out = True
            raise InspectionError("timeout") from None
        except aiohttp.WSServerHandshakeError as exc:
            raise InspectionError("access_denied" if exc.status in (401, 403) else "source_unavailable",
                                  authority_lost=exc.status in (401, 403)) from None
        except (aiohttp.ClientError, OSError, ValueError, TypeError, RecursionError):
            raise InspectionError("source_unavailable") from None
        finally:
            METRICS.inspection_response_bytes += consumed
            METRICS.inspection_timeout_count += int(timed_out)
            self._record(started, "alarmo_inspection_" + kind.value, timeout=timed_out)

    async def read_system_health(self, *, seconds: float = SYSTEM_HEALTH_SECONDS) -> dict:
        """HAMCP-591 B4: one bounded ``system_health/info`` subscription.

        One connection and one command; no retry, redirect, unsubscribe or
        other command. The read stops at ``finish``, at ``seconds`` or at
        the first frame past a cap, and every exit closes the connection.
        Returns ``{"initial", "updates", "finished"}``: the ``initial``
        event, the ``update`` events in order, and whether ``finish``
        arrived. The deadline passing after the ``initial`` event returns
        what arrived with ``finished`` false; before it, it is a timeout.
        """

        import math

        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= SYSTEM_HEALTH_SECONDS:
            raise ValueError("seconds")
        category = SYSTEM_HEALTH_COMMAND
        telemetry = current_telemetry()

        def authorized():
            if (telemetry is None or telemetry.core_dispatch_authorizer is None
                    or not telemetry.authorize_core_dispatch()):
                if telemetry is not None:
                    telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
                raise HomeAssistantUnavailableError(details=self._error_details(category))

        def malformed():
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(
                details=self._error_details(category, provider_response_received=True))

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result

        def constant(_value):
            raise ValueError("constant")

        def float_value(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError("float")
            return parsed

        async def no_retry(request, handler):
            try:
                return await handler(request)
            except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError):
                raise aiohttp.ClientConnectionError() from None

        async def reject_redirect(*_args):
            raise aiohttp.ClientConnectionError()

        authorized()
        started = time.perf_counter()
        telemetry.begin_ha_attempt(started)
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        frames = 0
        consumed = 0
        initial = None
        updates: list = []
        timed_out = False
        try:
            async with asyncio.timeout(seconds):
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=seconds), trust_env=False,
                    auto_decompress=False, middlewares=(no_retry,), trace_configs=[trace],
                ) as session:
                    async with session.ws_connect(
                        # aiohttp rejects at >= max_msg_size; the frame cap
                        # stays inclusive and is checked before decoding.
                        self.settings.websocket_url, max_msg_size=SYSTEM_HEALTH_FRAME_BYTES + 1,
                        autoping=False, compress=0,
                        timeout=aiohttp.ClientWSTimeout(ws_receive=seconds, ws_close=min(1, seconds)),
                    ) as websocket:
                        async def receive(limit=SYSTEM_HEALTH_FRAME_BYTES):
                            nonlocal frames, consumed
                            frames += 1
                            if frames > SYSTEM_HEALTH_FRAMES:
                                raise malformed()
                            frame = await websocket.receive()
                            if frame.type != aiohttp.WSMsgType.TEXT:
                                # MESSAGE_TOO_BIG, a close or a binary frame.
                                raise malformed()
                            size = len(frame.data.encode("utf-8"))
                            consumed += size
                            if size > limit or consumed > SYSTEM_HEALTH_BYTES:
                                raise malformed()
                            try:
                                data = json.loads(frame.data, object_pairs_hook=pairs,
                                                  parse_constant=constant, parse_float=float_value)
                            except (ValueError, TypeError, RecursionError):
                                raise malformed() from None
                            if type(data) is not dict:
                                raise malformed()
                            return data

                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if greeting.get("type") != "auth_required":
                            raise malformed()
                        await websocket.send_json({"type": "auth", "access_token": self.settings.ha_token})
                        auth = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if auth.get("type") != "auth_ok":
                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                            # HAMCP-181 b2-A: the command frame is not written.
                            raise AuthorizationError(details=self._error_details(category), call_not_sent=True)
                        authorized()
                        await websocket.send_json({"id": 1, "type": SYSTEM_HEALTH_COMMAND})
                        message = await receive()
                        if (message.get("type") != "result" or type(message.get("id")) is not int
                                or message["id"] != 1 or type(message.get("success")) is not bool):
                            raise malformed()
                        if message["success"] is False:
                            error = message.get("error")
                            code = error.get("code") if type(error) is dict else None
                            if code in ("unauthorized", "forbidden"):
                                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                                raise AuthorizationError(
                                    details=self._error_details(category, provider_response_received=True))
                            raise malformed()
                        if "result" not in message or "error" in message:
                            raise malformed()
                        while True:
                            message = await receive()
                            body = message.get("event")
                            if (frozenset(message) != _EVENT_KEYS or message["type"] != "event"
                                    or type(message["id"]) is not int or message["id"] != 1
                                    or type(body) is not dict):
                                raise malformed()
                            kind = body.get("type")
                            if initial is None:
                                if kind != "initial":
                                    raise malformed()
                                initial = body
                            elif kind == "update":
                                updates.append(body)
                            elif kind == "finish":
                                break
                            else:
                                raise malformed()
        except EngineeringServerError:
            raise
        except (asyncio.TimeoutError, TimeoutError) as exc:
            timed_out = True
            if initial is None:
                self._set_error(ErrorCode.HA_TIMEOUT)
                raise HomeAssistantTimeoutError(details=self._error_details(category)) from exc
        except aiohttp.WSServerHandshakeError as exc:
            status = int(exc.status)
            if status in {401, 403}:
                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                raise AuthorizationError(details=self._error_details(category, status=status),
                                         call_not_sent=True) from None
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(details=self._error_details(category, status=status)) from None
        except (aiohttp.ClientError, OSError) as exc:
            self._set_error(ErrorCode.HA_UNAVAILABLE)
            raise HomeAssistantUnavailableError(details=self._error_details(category)) from exc
        except (ValueError, TypeError, RecursionError):
            raise malformed() from None
        finally:
            self._record(started, category, timeout=timed_out)
        # The connection is closed; nothing is published without authority.
        authorized()
        return {"initial": initial, "updates": updates, "finished": not timed_out}

    async def read_thread_routers(self, *, seconds: float = THREAD_ROUTERS_SECONDS,
                                  quiet: float = THREAD_ROUTERS_QUIET) -> dict:
        """HAMCP-747 (ruling E2): one bounded ``thread/discover_routers`` subscription.

        One connection and one command; no retry, redirect, unsubscribe or
        other command. Events are read from the send until ``seconds`` have
        passed, or ``quiet`` seconds without an event once a router has been
        seen, or a cap is reached, and every exit closes the connection.
        Returns ``{"events", "end", "truncated"}``: the event bodies in
        order, why the read ended (``quiet``, ``window`` or ``cap``) and
        whether a cap ended it. The window ending before Core's result is a
        timeout; a frame past the frame or byte cap, or a router past
        ``THREAD_ROUTERS_MAX``, ends the read with ``truncated`` true.
        """

        import math

        if (type(seconds) not in (int, float) or type(quiet) not in (int, float)
                or not math.isfinite(seconds) or not math.isfinite(quiet)
                or not 0 < quiet <= seconds <= THREAD_ROUTERS_SECONDS):
            raise ValueError("seconds")
        category = THREAD_ROUTERS_COMMAND
        telemetry = current_telemetry()

        def authorized():
            if (telemetry is None or telemetry.core_dispatch_authorizer is None
                    or not telemetry.authorize_core_dispatch()):
                if telemetry is not None:
                    telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
                raise HomeAssistantUnavailableError(details=self._error_details(category))

        def malformed():
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(
                details=self._error_details(category, provider_response_received=True))

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result

        def constant(_value):
            raise ValueError("constant")

        def float_value(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError("float")
            return parsed

        async def no_retry(request, handler):
            try:
                return await handler(request)
            except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError):
                raise aiohttp.ClientConnectionError() from None

        async def reject_redirect(*_args):
            raise aiohttp.ClientConnectionError()

        class Capped(Exception):
            pass

        authorized()
        started = time.perf_counter()
        telemetry.begin_ha_attempt(started)
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        loop = asyncio.get_running_loop()
        total = seconds + THREAD_ROUTERS_CONNECT
        frames = 0
        consumed = 0
        events: list = []
        keys: set = set()
        result_seen = False
        end = "window"
        timed_out = False
        try:
            # Connect and authenticate within THREAD_ROUTERS_CONNECT; from the
            # send, the window, then one second to close.
            async with asyncio.timeout(THREAD_ROUTERS_CONNECT) as scope:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=total), trust_env=False,
                    auto_decompress=False, middlewares=(no_retry,), trace_configs=[trace],
                ) as session:
                    async with session.ws_connect(
                        # aiohttp rejects at >= max_msg_size; the frame cap
                        # stays inclusive and is checked before decoding.
                        self.settings.websocket_url, max_msg_size=THREAD_ROUTERS_FRAME_BYTES + 1,
                        autoping=False, compress=0,
                        timeout=aiohttp.ClientWSTimeout(ws_receive=total, ws_close=1),
                    ) as websocket:
                        async def receive(limit=THREAD_ROUTERS_FRAME_BYTES, *, until=None):
                            nonlocal frames, consumed
                            frames += 1
                            if frames > THREAD_ROUTERS_FRAMES:
                                raise Capped()
                            if until is None:
                                frame = await websocket.receive()
                            else:
                                frame = await asyncio.wait_for(websocket.receive(), max(0.0, until - loop.time()))
                            if frame.type != aiohttp.WSMsgType.TEXT:
                                # MESSAGE_TOO_BIG, a close or a binary frame.
                                raise malformed()
                            size = len(frame.data.encode("utf-8"))
                            if size > limit:
                                raise malformed()
                            consumed += size
                            if consumed > THREAD_ROUTERS_BYTES:
                                raise Capped()
                            try:
                                data = json.loads(frame.data, object_pairs_hook=pairs,
                                                  parse_constant=constant, parse_float=float_value)
                            except (ValueError, TypeError, RecursionError):
                                raise malformed() from None
                            if type(data) is not dict:
                                raise malformed()
                            return data

                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if greeting.get("type") != "auth_required":
                            raise malformed()
                        await websocket.send_json({"type": "auth", "access_token": self.settings.ha_token})
                        auth = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if auth.get("type") != "auth_ok":
                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                            # HAMCP-181 b2-A: the command frame is not written.
                            raise AuthorizationError(details=self._error_details(category), call_not_sent=True)
                        authorized()
                        await websocket.send_json({"id": 1, "type": THREAD_ROUTERS_COMMAND})
                        window_end = loop.time() + seconds
                        scope.reschedule(window_end + 1)
                        quiet_end = None
                        try:
                            while True:
                                until = window_end if quiet_end is None else min(window_end, quiet_end)
                                message = await receive(until=until)
                                if message.get("type") == "result":
                                    if (result_seen or type(message.get("id")) is not int or message["id"] != 1
                                            or type(message.get("success")) is not bool):
                                        raise malformed()
                                    if message["success"] is False:
                                        error = message.get("error")
                                        code = error.get("code") if type(error) is dict else None
                                        if code in ("unauthorized", "forbidden"):
                                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                                            raise AuthorizationError(details=self._error_details(
                                                category, provider_response_received=True))
                                        if code == "unknown_command":
                                            details = self._error_details(category, provider_response_received=True)
                                            details["provider_error_code"] = code
                                            self._set_error(ErrorCode.HA_API_ERROR)
                                            raise HomeAssistantApiError(details=details)
                                        raise malformed()
                                    if "result" not in message or "error" in message:
                                        raise malformed()
                                    result_seen = True
                                    if keys:
                                        quiet_end = loop.time() + quiet
                                    continue
                                body = message.get("event")
                                if (frozenset(message) != _EVENT_KEYS or message["type"] != "event"
                                        or type(message["id"]) is not int or message["id"] != 1
                                        or type(body) is not dict):
                                    raise malformed()
                                kind = body.get("type")
                                if (frozenset(body) != _ROUTER_EVENT_KINDS.get(kind)
                                        or type(body["key"]) is not str
                                        or (kind == "router_discovered" and type(body["data"]) is not dict)):
                                    raise malformed()
                                if kind == "router_discovered" and body["key"] not in keys:
                                    if len(keys) >= THREAD_ROUTERS_MAX:
                                        raise Capped()
                                    keys.add(body["key"])
                                events.append(body)
                                if keys and result_seen:
                                    quiet_end = loop.time() + quiet
                        except (asyncio.TimeoutError, TimeoutError):
                            if not result_seen:
                                raise
                            end = "quiet" if quiet_end is not None and quiet_end < window_end else "window"
                        except Capped:
                            if not result_seen:
                                raise malformed() from None
                            end = "cap"
        except EngineeringServerError:
            raise
        except Capped:
            # A cap before the command was sent.
            raise malformed() from None
        except (asyncio.TimeoutError, TimeoutError) as exc:
            if not result_seen:
                timed_out = True
                self._set_error(ErrorCode.HA_TIMEOUT)
                raise HomeAssistantTimeoutError(details=self._error_details(category)) from exc
            # The close outlasted its second; what arrived in the window stands.
        except aiohttp.WSServerHandshakeError as exc:
            status = int(exc.status)
            if status in {401, 403}:
                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                raise AuthorizationError(details=self._error_details(category, status=status),
                                         call_not_sent=True) from None
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(details=self._error_details(category, status=status)) from None
        except (aiohttp.ClientError, OSError) as exc:
            self._set_error(ErrorCode.HA_UNAVAILABLE)
            raise HomeAssistantUnavailableError(details=self._error_details(category)) from exc
        except (ValueError, TypeError, RecursionError):
            raise malformed() from None
        finally:
            self._record(started, category, timeout=timed_out)
        # The connection is closed; nothing is published without authority.
        authorized()
        return {"events": events, "end": end, "truncated": end == "cap"}

    async def read_matter_topology(self) -> dict:
        """HAMCP-747 (2.18 A2): one ``matter/network_topology`` read, ``refresh`` false.

        One connection and one command; no retry, redirect or other command.
        Authority is checked before the connection and after auth. The result
        frame is capped at ``MATTER_TOPOLOGY_FRAME_BYTES`` (``response_too_large``)
        and parsed with the strict JSON hooks in a worker thread. Returns Core's
        ``result`` dict. ``MATTER_TOPOLOGY_ERROR_CODES`` keep their code as
        ``provider_error_code``; ``unauthorized`` and ``forbidden`` are an
        ``AuthorizationError``; anything else is malformed.
        """

        return await self._read_one(
            {"type": MATTER_TOPOLOGY_COMMAND, "refresh": False}, frame_bytes=MATTER_TOPOLOGY_FRAME_BYTES,
            seconds=MATTER_TOPOLOGY_SECONDS, error_codes=MATTER_TOPOLOGY_ERROR_CODES, result_type=dict)

    async def read_zwave_network_status(self, entry_id: str) -> dict:
        """HAMCP-675 (2.18 A3): one ``zwave_js/network_status`` read for one
        config entry, as ``read_matter_topology`` (one connection and command,
        frame cap ``ZWAVE_NETWORK_FRAME_BYTES``, strict parse off the loop).
        An entry id outside the config entry id grammar connects nowhere.
        ``ZWAVE_NETWORK_ERROR_CODES`` keep their code."""

        if type(entry_id) is not str or CONFIG_ENTRY_ID.fullmatch(entry_id) is None:
            raise HomeAssistantApiError(details=self._error_details(ZWAVE_NETWORK_COMMAND))
        return await self._read_one(
            {"type": ZWAVE_NETWORK_COMMAND, "entry_id": entry_id}, frame_bytes=ZWAVE_NETWORK_FRAME_BYTES,
            seconds=ZWAVE_NETWORK_SECONDS, error_codes=ZWAVE_NETWORK_ERROR_CODES, result_type=dict)

    async def read_zha_devices(self) -> list:
        """HAMCP-675 (2.18 A3): one ``zha/devices`` read, as
        ``read_matter_topology`` with the frame cap ``ZHA_DEVICES_FRAME_BYTES``.
        Returns Core's ``result`` list. ``ZHA_DEVICES_ERROR_CODES`` keep their
        code."""

        return await self._read_one(
            {"type": ZHA_DEVICES_COMMAND}, frame_bytes=ZHA_DEVICES_FRAME_BYTES, seconds=ZHA_DEVICES_SECONDS,
            error_codes=ZHA_DEVICES_ERROR_CODES, result_type=list)

    async def _read_one(self, payload: dict, *, frame_bytes: int, seconds: float, error_codes: frozenset,
                        result_type: type):
        """One bounded command on its own connection (HAMCP-747 A2, shared by
        the A3 radio reads): ``payload`` is sent with id 1 and ``result`` must
        be ``result_type``."""

        import math

        category = payload["type"]
        telemetry = current_telemetry()

        def authorized():
            if (telemetry is None or telemetry.core_dispatch_authorizer is None
                    or not telemetry.authorize_core_dispatch()):
                if telemetry is not None:
                    telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
                raise HomeAssistantUnavailableError(details=self._error_details(category))

        def malformed():
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(
                details=self._error_details(category, provider_response_received=True))

        def too_large():
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(details={
                **self._error_details(category, provider_response_received=True),
                "reason": "response_too_large",
            })

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result

        def constant(_value):
            raise ValueError("constant")

        def float_value(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError("float")
            return parsed

        def parse(text):
            return json.loads(text, object_pairs_hook=pairs, parse_constant=constant,
                              parse_float=float_value)

        async def no_retry(request, handler):
            try:
                return await handler(request)
            except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError):
                raise aiohttp.ClientConnectionError() from None

        async def reject_redirect(*_args):
            raise aiohttp.ClientConnectionError()

        authorized()
        started = time.perf_counter()
        telemetry.begin_ha_attempt(started)
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        total = min(seconds, float(self.settings.ha_timeout_seconds))
        timed_out = False
        try:
            async with asyncio.timeout(total):
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=total), trust_env=False,
                    auto_decompress=False, middlewares=(no_retry,), trace_configs=[trace],
                ) as session:
                    async with session.ws_connect(
                        # aiohttp rejects at >= max_msg_size; the frame cap
                        # stays inclusive and is checked before decoding.
                        self.settings.websocket_url, max_msg_size=frame_bytes + 1,
                        autoping=False, compress=0,
                        timeout=aiohttp.ClientWSTimeout(ws_receive=total, ws_close=1),
                    ) as websocket:
                        async def receive(limit):
                            frame = await websocket.receive()
                            if (frame.type == aiohttp.WSMsgType.ERROR
                                    and isinstance(frame.data, aiohttp.WebSocketError)
                                    and frame.data.code == aiohttp.WSCloseCode.MESSAGE_TOO_BIG):
                                raise too_large()
                            if frame.type != aiohttp.WSMsgType.TEXT:
                                raise malformed()
                            if len(frame.data.encode("utf-8")) > limit:
                                raise too_large()
                            try:
                                data = (parse(frame.data) if limit <= SYSTEM_HEALTH_AUTH_BYTES
                                        else await asyncio.to_thread(parse, frame.data))
                            except (ValueError, TypeError, RecursionError):
                                raise malformed() from None
                            if type(data) is not dict:
                                raise malformed()
                            return data

                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if greeting.get("type") != "auth_required":
                            raise malformed()
                        await websocket.send_json({"type": "auth", "access_token": self.settings.ha_token})
                        auth = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if auth.get("type") != "auth_ok":
                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                            # HAMCP-181 b2-A: the command frame is not written.
                            raise AuthorizationError(details=self._error_details(category), call_not_sent=True)
                        authorized()
                        await websocket.send_json({"id": 1, **payload})
                        message = await receive(frame_bytes)
                        if (message.get("type") != "result" or type(message.get("id")) is not int
                                or message["id"] != 1 or type(message.get("success")) is not bool):
                            raise malformed()
                        if message["success"] is False:
                            error = message.get("error")
                            code = error.get("code") if type(error) is dict else None
                            if code in ("unauthorized", "forbidden"):
                                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                                raise AuthorizationError(details=self._error_details(
                                    category, provider_response_received=True))
                            if code in error_codes:
                                details = self._error_details(category, provider_response_received=True)
                                details["provider_error_code"] = code
                                self._set_error(ErrorCode.HA_API_ERROR)
                                raise HomeAssistantApiError(details=details)
                            raise malformed()
                        if "error" in message or type(message.get("result")) is not result_type:
                            raise malformed()
                        result = message["result"]
        except EngineeringServerError:
            raise
        except (asyncio.TimeoutError, TimeoutError) as exc:
            timed_out = True
            self._set_error(ErrorCode.HA_TIMEOUT)
            raise HomeAssistantTimeoutError(details=self._error_details(category)) from exc
        except aiohttp.WSServerHandshakeError as exc:
            status = int(exc.status)
            if status in {401, 403}:
                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                raise AuthorizationError(details=self._error_details(category, status=status),
                                         call_not_sent=True) from None
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(details=self._error_details(category, status=status)) from None
        except (aiohttp.ClientError, OSError) as exc:
            self._set_error(ErrorCode.HA_UNAVAILABLE)
            raise HomeAssistantUnavailableError(details=self._error_details(category)) from exc
        except (ValueError, TypeError, RecursionError):
            raise malformed() from None
        finally:
            self._record(started, category, timeout=timed_out)
        # The connection is closed; nothing is published without authority.
        authorized()
        return result

    def _require_template_authority(self):
        """Raise the flagged ``HomeAssistantUnavailableError`` unless dispatch authority holds."""

        telemetry = current_telemetry()
        if (telemetry is None or telemetry.core_dispatch_authorizer is None
                or not telemetry.authorize_core_dispatch()):
            if telemetry is not None:
                telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
            lost = HomeAssistantUnavailableError(details=self._error_details(TEMPLATE_RENDER_COMMAND))
            setattr(lost, DISPATCH_AUTHORITY_LOST, True)
            raise lost

    async def read_template_render(
        self, template: str, *, seconds: float = TEMPLATE_RENDER_SECONDS,
        variables: dict | None = None, strict: bool = False, report: bool = False,
    ) -> dict:
        """HAMCP-646: ``_read_template_render``, with authority revalidated behind a listener failure.

        A caller keeps its REST reply when this read fails as an API error, a
        timeout or an unreachable Core (the listeners are then missing, not the
        reply). Authority is checked before the connection, after auth and after
        the close, but a failure leaves before the last check. So the failure is
        re-checked here: a lost authority raises the flagged
        ``HomeAssistantUnavailableError`` ahead of it, and nothing is kept.
        """

        try:
            return await self._read_template_render(
                template, seconds=seconds, variables=variables, strict=strict, report=report)
        except (HomeAssistantApiError, HomeAssistantTimeoutError, HomeAssistantUnavailableError) as failure:
            if not getattr(failure, DISPATCH_AUTHORITY_LOST, False):
                self._require_template_authority()
            raise

    async def _read_template_render(
        self, template: str, *, seconds: float = TEMPLATE_RENDER_SECONDS,
        variables: dict | None = None, strict: bool = False, report: bool = False,
    ) -> dict:
        """HAMCP-646: one bounded ``render_template`` subscription, for its listeners.

        Core reports which entities, domains and time a template tracks only
        on this subscription; REST ``POST /template`` cannot. One connection
        and one subscription; no retry or redirect. The read stops at the
        first verdict event, at ``seconds`` or at the first frame past a cap.
        Once Core has accepted the command, every exit sends one explicit
        ``unsubscribe_events`` for it before the close (the subscription is
        released, not abandoned); a refused command registered nothing, so
        none is sent. The connection is never reused. Returns
        ``{"result", "listeners"}`` from the verdict, ``listeners`` checked
        to be ``{"all", "time"}`` booleans and ``{"domains", "entities"}``
        string lists. An ERROR event, a refusal, an unexpected frame or the
        frame cap is ``HomeAssistantApiError``; no verdict by ``seconds``
        is ``HomeAssistantTimeoutError``. Core's error text is not carried.

        Core awaits a template preflight (it may send WARNING events) before
        it registers the subscription and sends the result, and a close in
        that window leaves the registration behind. So WARNING events before
        the result are read and dropped, and any exit before the result (a
        cancel included) reads on until the command's deadline plus one grace
        for it; when Core accepted the command the unsubscribe is sent. The
        command's own ``timeout`` makes Core end its preflight within
        ``seconds`` of receiving it, so that read covers it. The command's
        deadline never passes ``seconds + 2 * grace`` after the call began: a
        slow connect or auth shortens the ``timeout`` it sends to what is
        left. Each cleanup step (the late-result read, the unsubscribe, the
        close with its frame write) has its own grace. Worst case is
        ``seconds + 5 * grace``: the ``seconds + 2 * grace`` bound, then the
        three steps. The cleanup starts by disarming that bound when an early
        exit left it armed, so it cannot cut the late-result read short; the
        steps' own graces bound it from there. A preflight that outlasts the
        command's own ``timeout`` (a stalled Core event loop) can still
        register after the close; nothing here can release it.

        Dispatch authority is checked before the connection, after auth and
        after the close; a lost authority is a ``HomeAssistantUnavailableError``
        flagged ``DISPATCH_AUTHORITY_LOST``, which the caller must not
        confuse with an unreachable Core. The template may be empty.

        HAMCP-710 (B10): ``report`` is the evaluation read. The command also
        carries ``variables`` (a dict) and ``strict`` when given, ``seconds``
        may reach ``TEMPLATE_EVALUATE_MAX_SECONDS`` and the frame cap is
        ``TEMPLATE_EVALUATE_FRAMES``. Core's text is then carried whole (each
        frame is bounded; at most ``TEMPLATE_REPORT_MESSAGES`` warnings, more
        set ``report_truncated``), for the caller to screen before any cut:
        WARNING events become ``warnings``; the first ERROR event, before or
        after the result, ends the read with ``outcome`` ``template_error``
        and its text under ``error``; a ``template_error`` refusal is the
        same outcome, or ``execution_timeout`` for Core's preflight timeout.
        A render is ``outcome`` ``rendered`` with ``result`` and
        ``listeners``. The subscription is released on every path as above.
        Without ``report`` the command, the bounds and the replies are
        unchanged, and ``variables`` or ``strict`` is refused.
        """

        import math

        if type(report) is not bool or type(strict) is not bool:
            raise ValueError("report")
        if variables is not None and type(variables) is not dict:
            raise ValueError("variables")
        if not report and (variables is not None or strict):
            raise ValueError("variables")
        maximum = TEMPLATE_EVALUATE_MAX_SECONDS if report else TEMPLATE_RENDER_MAX_SECONDS
        frame_cap = TEMPLATE_EVALUATE_FRAMES if report else TEMPLATE_RENDER_FRAMES
        if (type(seconds) not in (int, float) or not math.isfinite(seconds)
                or not 0 < seconds <= maximum):
            raise ValueError("seconds")
        if type(template) is not str:
            raise ValueError("template")
        warnings: list[str] = []
        truncated = False

        def note(message):
            nonlocal truncated
            if len(warnings) >= TEMPLATE_REPORT_MESSAGES:
                truncated = True
            else:
                warnings.append(message["event"]["error"])

        def failed(text):
            outcome = ("execution_timeout" if text.startswith(TEMPLATE_EXECUTION_TIMEOUT_PREFIX)
                       else "template_error")
            reply = {"outcome": outcome, "error": text, "warnings": list(warnings)}
            if truncated:
                reply["report_truncated"] = True
            return reply
        category = TEMPLATE_RENDER_COMMAND
        telemetry = current_telemetry()
        grace = min(1.0, float(seconds))

        def authorized():
            self._require_template_authority()

        def malformed():
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(
                details=self._error_details(category, provider_response_received=True))

        def level_event(message, level):
            body = message.get("event")
            return (frozenset(message) == _EVENT_KEYS and message["type"] == "event"
                    and type(message["id"]) is int and message["id"] == 1 and type(body) is dict
                    and body.get("level") == level and type(body.get("error")) is str
                    and "listeners" not in body)

        def warning_event(message):
            return level_event(message, "WARNING")

        def error_event(message):
            # Only the evaluation read takes Core's ERROR events; the listener read refuses them.
            return report and level_event(message, "ERROR")

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result

        def constant(_value):
            raise ValueError("constant")

        def float_value(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError("float")
            return parsed

        def checked_listeners(value):
            if type(value) is not dict or set(value) != {*_TEMPLATE_LISTENER_FLAGS, *_TEMPLATE_LISTENER_LISTS}:
                raise malformed()
            if any(type(value[key]) is not bool for key in _TEMPLATE_LISTENER_FLAGS):
                raise malformed()
            for key in _TEMPLATE_LISTENER_LISTS:
                if type(value[key]) is not list or any(type(item) is not str for item in value[key]):
                    raise malformed()
            return value

        async def no_retry(request, handler):
            try:
                return await handler(request)
            except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError):
                raise aiohttp.ClientConnectionError() from None

        async def reject_redirect(*_args):
            raise aiohttp.ClientConnectionError()

        authorized()
        started = time.perf_counter()
        telemetry.begin_ha_attempt(started)
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        loop = asyncio.get_running_loop()
        bound_end = loop.time() + seconds + 2 * grace
        frames = 0
        consumed = 0
        verdict = None
        timed_out = False
        try:
            # One bound over every step, the connect and the auth writes included (aiohttp's
            # send has no timeout of its own). The cleanup in the ``finally`` below runs after
            # it has fired, each step on its own grace: the late-result read, the unsubscribe
            # and the close.
            async with asyncio.timeout(seconds + 2 * grace) as outer:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=seconds + grace), trust_env=False,
                    auto_decompress=False, middlewares=(no_retry,), trace_configs=[trace],
                ) as session:
                    async with _closing_within(session.ws_connect(
                        self.settings.websocket_url, max_msg_size=SYSTEM_HEALTH_FRAME_BYTES + 1,
                        autoping=False, compress=0,
                        timeout=aiohttp.ClientWSTimeout(ws_receive=seconds + grace, ws_close=grace),
                    ), grace) as websocket:
                        async def receive(limit=SYSTEM_HEALTH_FRAME_BYTES):
                            nonlocal frames, consumed
                            frames += 1
                            if frames > frame_cap:
                                raise malformed()
                            frame = await websocket.receive()
                            if frame.type != aiohttp.WSMsgType.TEXT:
                                # MESSAGE_TOO_BIG, a close or a binary frame.
                                raise malformed()
                            size = len(frame.data.encode("utf-8"))
                            consumed += size
                            if size > limit or consumed > SYSTEM_HEALTH_BYTES:
                                raise malformed()
                            try:
                                data = json.loads(frame.data, object_pairs_hook=pairs,
                                                  parse_constant=constant, parse_float=float_value)
                            except (ValueError, TypeError, RecursionError):
                                raise malformed() from None
                            if type(data) is not dict:
                                raise malformed()
                            return data

                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if greeting.get("type") != "auth_required":
                            raise malformed()
                        await websocket.send_json({"type": "auth", "access_token": self.settings.ha_token})
                        auth = await receive(SYSTEM_HEALTH_AUTH_BYTES)
                        if auth.get("type") != "auth_ok":
                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                            # HAMCP-181 b2-A: the command frame is not written.
                            raise AuthorizationError(details=self._error_details(category), call_not_sent=True)
                        authorized()
                        # Core ends its preflight ``timeout`` after it receives the command, so
                        # no registration can come later than this deadline (plus the network).
                        # A slow connect or auth leaves less than ``seconds`` before the outer
                        # bound; the command then asks for what is left, never more.
                        now = loop.time()
                        remaining = min(seconds, bound_end - now)
                        if remaining <= 0:
                            raise asyncio.TimeoutError
                        command_timeout = float(seconds) if remaining >= seconds else remaining
                        deadline = now + remaining
                        sent = resolved = subscribed = False

                        async def settle():
                            # Core awaits its template preflight before it registers the
                            # subscription and sends the result. A close during that wait
                            # leaves the registration behind, so an exit before the result
                            # reads on until the command's deadline plus the grace, to release
                            # it. True when Core accepted the command.
                            end = max(loop.time(), deadline) + grace
                            try:
                                while True:
                                    late = await asyncio.wait_for(receive(), max(0.0, end - loop.time()))
                                    if late.get("type") == "result":
                                        return (late.get("id") == 1 and type(late.get("id")) is int
                                                and late.get("success") is True)
                                    if not (warning_event(late) or error_event(late)):
                                        return False
                            except Exception:
                                return False

                        try:
                            sent = True
                            command = {
                                "id": 1, "type": TEMPLATE_RENDER_COMMAND, "template": template,
                                "timeout": command_timeout, "report_errors": True}
                            if variables is not None:
                                command["variables"] = variables
                            if strict:
                                command["strict"] = True
                            await websocket.send_json(command)
                            while True:
                                message = await asyncio.wait_for(receive(), deadline - loop.time())
                                if message.get("type") == "event" and warning_event(message):
                                    # A preflight warning, counted by the frame cap; carried only
                                    # by the evaluation read.
                                    if report:
                                        note(message)
                                    continue
                                if error_event(message):
                                    # Core's setup render failed; the result still follows, and the
                                    # cleanup below reads it and releases the subscription.
                                    verdict = failed(message["event"]["error"])
                                break
                            if verdict is None and (
                                    message.get("type") != "result" or type(message.get("id")) is not int
                                    or message["id"] != 1 or type(message.get("success")) is not bool):
                                raise malformed()
                            resolved = verdict is None
                            if verdict is None and message["success"] is False:
                                # Core registers the subscription only after a successful
                                # setup: a refused command has nothing to release.
                                error = message.get("error")
                                code = error.get("code") if type(error) is dict else None
                                if code in ("unauthorized", "forbidden"):
                                    self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                                    raise AuthorizationError(
                                        details=self._error_details(category, provider_response_received=True))
                                text = error.get("message") if type(error) is dict else None
                                if not report or code != "template_error" or type(text) is not str:
                                    raise malformed()
                                verdict = failed(text)
                            elif verdict is None:
                                subscribed = True
                                if "result" not in message or "error" in message:
                                    raise malformed()
                            while verdict is None:
                                message = await asyncio.wait_for(receive(), deadline - loop.time())
                                body = message.get("event")
                                if (frozenset(message) != _EVENT_KEYS or message["type"] != "event"
                                        or type(message["id"]) is not int or message["id"] != 1
                                        or type(body) is not dict):
                                    raise malformed()
                                if "listeners" in body:
                                    if "error" in body or "result" not in body:
                                        raise malformed()
                                    verdict = {"result": body["result"],
                                               "listeners": checked_listeners(body["listeners"])}
                                    if report:
                                        verdict = {"outcome": "rendered", **verdict,
                                                   "warnings": list(warnings)}
                                        if truncated:
                                            verdict["report_truncated"] = True
                                elif body.get("level") == "WARNING" and type(body.get("error")) is str:
                                    if report:
                                        note(message)
                                    continue  # counted by the frame cap
                                elif error_event(message):
                                    verdict = failed(body["error"])
                                else:
                                    # An ERROR-level event or any other shape: no verdict.
                                    raise malformed()
                        finally:
                            if sent and not websocket.closed:
                                # An exit before the bound fired (a cancel, an unexpected frame)
                                # leaves it armed: it would cut the late-result read short and
                                # close before Core registers. The cleanup below has its own
                                # bounds, so the bound is done once it starts. When it has fired
                                # already, nothing is left to disarm.
                                if not outer.expired():
                                    outer.reschedule(None)
                                if not resolved:
                                    subscribed = await settle()
                                if subscribed:
                                    try:
                                        await asyncio.wait_for(websocket.send_json({
                                            "id": 2, "type": "unsubscribe_events", "subscription": 1}), grace)
                                    except (aiohttp.ClientError, OSError, asyncio.TimeoutError, TimeoutError,
                                            RuntimeError):
                                        pass  # the close below still ends the subscription
        except EngineeringServerError:
            raise
        except (asyncio.TimeoutError, TimeoutError) as exc:
            timed_out = True
            self._set_error(ErrorCode.HA_TIMEOUT)
            raise HomeAssistantTimeoutError(details=self._error_details(category)) from exc
        except aiohttp.WSServerHandshakeError as exc:
            status = int(exc.status)
            if status in {401, 403}:
                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                raise AuthorizationError(details=self._error_details(category, status=status),
                                         call_not_sent=True) from None
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(details=self._error_details(category, status=status)) from None
        except (aiohttp.ClientError, OSError) as exc:
            self._set_error(ErrorCode.HA_UNAVAILABLE)
            raise HomeAssistantUnavailableError(details=self._error_details(category)) from exc
        except (ValueError, TypeError, RecursionError):
            raise malformed() from None
        finally:
            self._record(started, category, timeout=timed_out)
        # The connection is closed; nothing is published without authority.
        authorized()
        return verdict

    async def command(self, payload: dict) -> Any:
        category = self._category(payload)
        telemetry = current_telemetry()
        if telemetry is not None and not telemetry.authorize_core_dispatch():
            telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
            raise HomeAssistantUnavailableError(
                details=self._error_details(category)
            )
        started = time.perf_counter()
        if telemetry:
            telemetry.begin_ha_attempt(started)
        timeout = aiohttp.ClientTimeout(total=self.settings.ha_timeout_seconds)
        websocket_timeout = aiohttp.ClientWSTimeout(
            ws_receive=self.settings.ha_timeout_seconds,
            ws_close=self.settings.ha_timeout_seconds,
        )
        recorded = False

        def record(*, timeout=False):
            nonlocal recorded
            if not recorded:
                recorded = True
                self._record(started, category, timeout=timeout)

        try:
            async with aiohttp.ClientSession(timeout=timeout, **session_options()) as session:
                async with session.ws_connect(
                    self.settings.websocket_url,
                    timeout=websocket_timeout,
                    **({"max_msg_size": MAX_READ_BYTES} if SINGLE_READ.get() else {}),
                ) as websocket:
                    message = await websocket.receive_json()
                    if message.get("type") != "auth_required":
                        record()
                        self._set_error(ErrorCode.HA_API_ERROR)
                        raise HomeAssistantApiError(
                            details=self._error_details(category)
                        )
                    await websocket.send_json(
                        {"type": "auth", "access_token": self.settings.ha_token}
                    )
                    message = await websocket.receive_json()
                    if message.get("type") != "auth_ok":
                        record()
                        self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                        # HAMCP-181 b2-A: the command frame is not written.
                        raise AuthorizationError(
                            details=self._error_details(category),
                            call_not_sent=True,
                        )
                    if (
                        payload.get("type") == GOVERNED_SAVE_COMMAND
                        and telemetry is not None
                        and not telemetry.authorize_core_dispatch()
                    ):
                        # HAMCP-641 R1: the bound authority is checked again
                        # after authentication; a retired generation sends
                        # no save frame.
                        record()
                        self._set_error(ErrorCode.PROVIDER_UNAVAILABLE)
                        raise AuthorizationError(
                            details=self._error_details(category),
                            call_not_sent=True,
                        )
                    await websocket.send_json({"id": 1, **payload})
                    mark_provider_frame_written()  # HAMCP-644 D27
                    while True:
                        message = await websocket.receive_json()
                        if message.get("id") != 1 or message.get("type") != "result":
                            continue
                        record()
                        if message.get("success"):
                            return message.get("result")
                        error = message.get("error") or {}
                        error_code = str(error.get("code", "")).lower()
                        if error_code in {"unauthorized", "forbidden"}:
                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                            raise AuthorizationError(
                                details=self._error_details(
                                    category,
                                    provider_response_received=True,
                                )
                            )
                        status = 404 if error_code in {"404", "not_found"} else None
                        self._set_error(ErrorCode.HA_API_ERROR)
                        details = self._error_details(
                            category,
                            status=status,
                            provider_response_received=True,
                        )
                        if (
                            payload.get("type") == GOVERNED_SAVE_COMMAND
                            and error_code in GOVERNED_SAVE_ERROR_CODES
                        ):
                            # HAMCP-641 R4: a bounded Core code, never a message.
                            details["provider_error_code"] = error_code
                        elif (
                            payload.get("type") == CONDITION_TEST_COMMAND
                            and error_code in CONDITION_TEST_ERROR_CODES
                        ):
                            # HAMCP-710 (B10): the code. R714-01: Core's message is
                            # held whole beside the details, never cut here; the
                            # caller screens it for every known secret, then cuts.
                            details["provider_error_code"] = error_code
                            refusal = HomeAssistantApiError(details=details)
                            if type(error.get("message")) is str:
                                setattr(refusal, CONDITION_REFUSAL_MESSAGE, error["message"])
                            raise refusal
                        elif payload.get("type") in RADIO_COMMANDS and error_code in RADIO_ERROR_CODES:
                            # HAMCP-747: a bounded Core code, never a message.
                            details["provider_error_code"] = error_code
                        raise HomeAssistantApiError(details=details)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            record(timeout=True)
            self._set_error(ErrorCode.HA_TIMEOUT)
            raise HomeAssistantTimeoutError(
                details=self._error_details(category)
            ) from exc
        except aiohttp.WSServerHandshakeError as exc:
            record()
            status = int(exc.status)
            if status in {401, 403}:
                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                # HAMCP-181 b2-A: the handshake failed before any frame.
                raise AuthorizationError(
                    details=self._error_details(category, status=status),
                    call_not_sent=True,
                ) from exc
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(
                details=self._error_details(category, status=status)
            ) from exc
        except (aiohttp.ClientConnectionError, OSError) as exc:
            record()
            self._set_error(ErrorCode.HA_UNAVAILABLE)
            raise HomeAssistantUnavailableError(
                details=self._error_details(category)
            ) from exc
        finally:
            # Scoped transport refusals/cancellation may exit before a response.
            # Complete attempt timing once without altering normal call behavior.
            if SINGLE_READ.get():
                record()

    async def read_condition_test(self, condition: Any, *, variables: dict | None = None) -> dict:
        """HAMCP-710 (B10): Core's admin-only ``test_condition``, one command.

        Sends ``condition`` and, when given, ``variables``; nothing else. The
        reply must be ``{"result": bool}`` with an optional
        ``template_errors`` list of strings (Core 2026.12.2
        websocket_api/commands.py:1250-1269). It is returned as
        ``{"result", "template_errors", "report_truncated"?}``, at most
        ``TEMPLATE_REPORT_MESSAGES`` messages kept, each whole for the caller
        to screen before any cut (R714-01). Any other shape is a provider
        error. A refusal is raised as ``command`` raises it.
        """
        if variables is not None and type(variables) is not dict:
            raise ValueError("variables")
        payload: dict[str, Any] = {"type": CONDITION_TEST_COMMAND, "condition": condition}
        if variables is not None:
            payload["variables"] = variables
        reply = await self.command(payload)
        errors = reply.get("template_errors", []) if type(reply) is dict else None
        if (type(reply) is not dict or not set(reply) <= {"result", "template_errors"}
                or type(reply.get("result")) is not bool or type(errors) is not list
                or any(type(item) is not str for item in errors)):
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(details=self._error_details(
                CONDITION_TEST_COMMAND, provider_response_received=True))
        verdict = {"result": reply["result"], "template_errors": errors[:TEMPLATE_REPORT_MESSAGES]}
        if len(errors) > TEMPLATE_REPORT_MESSAGES:
            verdict["report_truncated"] = True
        return verdict

    async def command_batch(self, payloads: list[dict]) -> list[tuple[bool, Any]]:
        """Pipeline fixed read-only commands over one authenticated connection.

        Returns one ``(success, result_or_error_code)`` pair per payload, in
        order. Per-command errors stay per command; transport, authentication,
        timeout or protocol failures raise and invalidate the whole batch.
        """

        category = "websocket_batch"
        payloads = list(payloads)
        if len(payloads) > MAX_BATCH_COMMANDS or not all(
            batch_command_allowed(payload) for payload in payloads
        ):
            raise HomeAssistantApiError(
                details={**self._error_details(category), "reason": "command_not_allowed"}
            )
        if not payloads:
            return []
        telemetry = current_telemetry()

        def authorize() -> None:
            if telemetry is not None and not telemetry.authorize_core_dispatch():
                telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
                raise HomeAssistantUnavailableError(
                    details=self._error_details(category)
                )

        authorize()
        started = time.perf_counter()
        if telemetry:
            telemetry.begin_ha_attempt(started)
        timeout = aiohttp.ClientTimeout(total=self.settings.ha_timeout_seconds)
        websocket_timeout = aiohttp.ClientWSTimeout(
            ws_receive=self.settings.ha_timeout_seconds,
            ws_close=self.settings.ha_timeout_seconds,
        )
        results: list[tuple[bool, Any] | None] = [None] * len(payloads)

        def malformed() -> HomeAssistantApiError:
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(
                details={
                    **self._error_details(category, provider_response_received=True),
                    "reason": "malformed_response",
                }
            )

        def too_large() -> HomeAssistantApiError:
            self._set_error(ErrorCode.HA_API_ERROR)
            return HomeAssistantApiError(
                details={
                    **self._error_details(category, provider_response_received=True),
                    "reason": "response_too_large",
                }
            )

        timed_out = False
        try:
            async with aiohttp.ClientSession(timeout=timeout, **session_options()) as session:
                async with session.ws_connect(
                    self.settings.websocket_url, timeout=websocket_timeout
                ) as websocket:
                    message = await websocket.receive_json()
                    if message.get("type") != "auth_required":
                        self._set_error(ErrorCode.HA_API_ERROR)
                        raise HomeAssistantApiError(details=self._error_details(category))
                    await websocket.send_json(
                        {"type": "auth", "access_token": self.settings.ha_token}
                    )
                    message = await websocket.receive_json()
                    if message.get("type") != "auth_ok":
                        self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                        # HAMCP-181 b2-A: no command frame is written.
                        raise AuthorizationError(
                            details=self._error_details(category),
                            call_not_sent=True,
                        )
                    sent = 0
                    received = 0
                    while received < len(payloads):
                        while sent < len(payloads) and sent - received < BATCH_WINDOW:
                            # Authority may be withdrawn mid-batch; never send past it.
                            authorize()
                            await websocket.send_json({"id": sent + 1, **payloads[sent]})
                            sent += 1
                        frame = await websocket.receive()
                        if (
                            frame.type == aiohttp.WSMsgType.ERROR
                            and getattr(frame.data, "code", None)
                            == aiohttp.WSCloseCode.MESSAGE_TOO_BIG
                        ):
                            raise too_large()
                        if frame.type != aiohttp.WSMsgType.TEXT:
                            raise malformed()
                        message = frame.json()
                        if type(message) is not dict:
                            raise malformed()
                        if message.get("type") != "result":
                            continue
                        message_id = message.get("id")
                        if (
                            type(message_id) is not int
                            or not 1 <= message_id <= sent
                            or results[message_id - 1] is not None
                        ):
                            raise malformed()
                        received += 1
                        if message.get("success") is True:
                            results[message_id - 1] = (True, message.get("result"))
                            continue
                        error = message.get("error")
                        error_code = (
                            str(error.get("code", "")).lower()[:64]
                            if isinstance(error, dict) else ""
                        )
                        if error_code in {"unauthorized", "forbidden"}:
                            self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                            raise AuthorizationError(
                                details=self._error_details(
                                    category, provider_response_received=True
                                )
                            )
                        results[message_id - 1] = (False, error_code or "error")
        except (asyncio.TimeoutError, TimeoutError) as exc:
            timed_out = True
            self._set_error(ErrorCode.HA_TIMEOUT)
            raise HomeAssistantTimeoutError(
                details=self._error_details(category)
            ) from exc
        except aiohttp.WSServerHandshakeError as exc:
            status = int(exc.status)
            if status in {401, 403}:
                self._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                # HAMCP-181 b2-A: the handshake failed before any frame.
                raise AuthorizationError(
                    details=self._error_details(category, status=status),
                    call_not_sent=True,
                ) from exc
            self._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(
                details=self._error_details(category, status=status)
            ) from exc
        except (aiohttp.ClientConnectionError, OSError) as exc:
            self._set_error(ErrorCode.HA_UNAVAILABLE)
            raise HomeAssistantUnavailableError(
                details=self._error_details(category)
            ) from exc
        except (TypeError, ValueError) as exc:
            raise malformed() from exc
        finally:
            self._record(started, category, timeout=timed_out)
        return [item for item in results if item is not None]


# HAMCP-431 (release 2.11.0 Lane C GO, 2026-11-27): the trace-watch poller
# holds one authenticated Core connection instead of opening one for every
# frame. A connection is used for at most this long; the next frame opens a
# new one.
HELD_SESSION_MAX_AGE_SECONDS = 600.0
# Frames Core sends that are not the awaited result (the poller subscribes to
# nothing). Past this many since the last frame was written, the connection
# is closed as a protocol error.
HELD_SESSION_UNSOLICITED_FRAMES = 32
# Bound on the close handshake of a dropped connection.
HELD_SESSION_CLOSE_SECONDS = 1.0
HELD_SESSION_CLOSE_REASONS = frozenset({
    "max_age", "generation_changed", "authority_refused", "authorization_failure",
    "timeout", "cancelled", "transport_error", "protocol_error", "connection_closed",
    "no_active_watch", "authority_unavailable", "tick_failed", "shutdown",
})


class _HeldSessionEnded(Exception):
    """Internal: the held connection ended while a frame waited for its result."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class HeldWebSocketSession:
    """One held Core connection for the trace-watch poller (HAMCP-431).

    ``command`` keeps the contract and error mapping of
    ``HomeAssistantWebSocketClient.command``. One frame is in flight at a
    time. Every frame passes the current request's Core dispatch gate before
    a connection is opened or reused, and a newly opened connection passes it
    again before the frame is written. An absent request or authorizer
    refuses: the no-authorizer default never applies here. A refusal writes
    nothing and closes the connection.

    The connection is closed at ``max_age_seconds`` (checked before every
    frame), when ``bind`` names a different Core generation, on an
    authorization-failure result, a timeout, cancellation, a transport or
    protocol error, and when the owner calls ``discard`` or ``close`` (no
    active watch, no Core authority, a failed tick, shutdown). While the
    connection is idle a background reader answers Core's heartbeat pings and
    hands each result to the one waiting frame. Nothing is persisted.
    """

    def __init__(self, settings: Settings, *, max_age_seconds: float = HELD_SESSION_MAX_AGE_SECONDS,
                 clock=time.monotonic):
        self.settings = settings
        self._client = HomeAssistantWebSocketClient(settings)
        self.max_age_seconds = max_age_seconds
        self._clock = clock
        self._lock = asyncio.Lock()
        self._session: aiohttp.ClientSession | None = None
        self._websocket: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._waiter: tuple[int, asyncio.Future] | None = None
        self._frame_id = 0
        self._unsolicited = 0
        self._opened_at: float | None = None
        self._generation = None
        self._closing: set[asyncio.Task] = set()
        # Runtime-only counters for health and tests.
        self.opened = 0
        self.frames = 0
        self.last_close_reason: str | None = None

    @property
    def is_open(self) -> bool:
        return self._websocket is not None

    def health(self) -> dict:
        return {"open": self.is_open, "opened": self.opened, "frames": self.frames,
                "last_close_reason": self.last_close_reason}

    def bind(self, generation) -> None:
        """Tie the connection to the tick's admitted Core generation."""

        if self._websocket is not None and generation != self._generation:
            self.discard("generation_changed")
        self._generation = generation

    def discard(self, reason: str) -> None:
        """Detach the connection now; no later frame can be written on it.

        The close handshake runs in the background and ``close`` waits for it.
        """

        websocket, session, reader, waiter = (
            self._websocket, self._session, self._reader, self._waiter)
        self._websocket = self._session = self._reader = self._waiter = None
        self._opened_at = None
        if waiter is not None and not waiter[1].done():
            waiter[1].set_exception(_HeldSessionEnded(reason))
        if websocket is None and session is None:
            return
        self.last_close_reason = (reason if reason in HELD_SESSION_CLOSE_REASONS
                                  else "transport_error")
        task = asyncio.get_running_loop().create_task(
            self._shut(websocket, session, reader), name="trace-watch-session-close")
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def close(self, reason: str) -> None:
        self.discard(reason)
        if self._closing:
            await asyncio.gather(*tuple(self._closing), return_exceptions=True)

    @staticmethod
    async def _shut(websocket, session, reader) -> None:
        try:
            if reader is not None and reader is not asyncio.current_task():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if websocket is not None:
                async with asyncio.timeout(HELD_SESSION_CLOSE_SECONDS):
                    await websocket.close()
        except (Exception, asyncio.TimeoutError):
            pass
        finally:
            if session is not None:
                try:
                    await session.close()
                except Exception:
                    pass

    @staticmethod
    def _authorized(telemetry) -> bool:
        return (telemetry is not None and telemetry.core_dispatch_authorizer is not None
                and telemetry.authorize_core_dispatch() is True)

    def _refuse(self, telemetry, category: str) -> HomeAssistantUnavailableError:
        self.discard("authority_refused")
        if telemetry is not None:
            telemetry.error_code = ErrorCode.PROVIDER_UNAVAILABLE.value
        return HomeAssistantUnavailableError(details=self._client._error_details(category))

    async def _open(self, category: str) -> None:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None),
                                        **session_options())
        self._session = session
        websocket = await session.ws_connect(
            self.settings.websocket_url,
            timeout=aiohttp.ClientWSTimeout(
                ws_receive=None,
                ws_close=min(HELD_SESSION_CLOSE_SECONDS, self.settings.ha_timeout_seconds)),
        )
        self._websocket = websocket
        message = await self._handshake_frame(websocket)
        if type(message) is not dict or message.get("type") != "auth_required":
            self.discard("protocol_error")
            self._client._set_error(ErrorCode.HA_API_ERROR)
            raise HomeAssistantApiError(details=self._client._error_details(category))
        await websocket.send_json({"type": "auth", "access_token": self.settings.ha_token})
        message = await self._handshake_frame(websocket)
        if type(message) is not dict or message.get("type") != "auth_ok":
            self.discard("authorization_failure")
            self._client._set_error(ErrorCode.AUTHORIZATION_FAILURE)
            # HAMCP-181 b2-A: the command frame is not written.
            raise AuthorizationError(details=self._client._error_details(category),
                                     call_not_sent=True)
        self._opened_at = self._clock()
        self.opened += 1
        self._reader = asyncio.get_running_loop().create_task(
            self._read(websocket), name="trace-watch-session-reader")

    @staticmethod
    async def _handshake_frame(websocket):
        message = await websocket.receive()
        if message.type is aiohttp.WSMsgType.TEXT:
            return json.loads(message.data)
        if message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                            aiohttp.WSMsgType.CLOSED):
            raise _HeldSessionEnded("connection_closed")
        raise _HeldSessionEnded("protocol_error")

    async def _read(self, websocket) -> None:
        """Answer pings (inside ``receive``) and route results until the end."""

        reason = "connection_closed"
        try:
            while True:
                message = await websocket.receive()
                if message.type is aiohttp.WSMsgType.TEXT:
                    if not self._deliver(json.loads(message.data)):
                        reason = "protocol_error"
                        break
                    continue
                if message.type not in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                                        aiohttp.WSMsgType.CLOSED):
                    reason = "protocol_error"
                break
        except asyncio.CancelledError:
            raise
        except (ValueError, TypeError, RecursionError):
            reason = "protocol_error"
        except (aiohttp.ClientError, OSError):
            reason = "transport_error"
        if self._websocket is websocket:
            self.discard(reason)

    def _deliver(self, data) -> bool:
        if type(data) is not dict:
            return False
        if data.get("type") == "result":
            waiter = self._waiter
            frame_id = data.get("id")
            if waiter is None or type(frame_id) is not int or frame_id != waiter[0]:
                return False
            if not waiter[1].done():
                waiter[1].set_result(data)
            return True
        self._unsolicited += 1
        return self._unsolicited <= HELD_SESSION_UNSOLICITED_FRAMES

    async def _exchange(self, payload: dict) -> dict:
        self._frame_id += 1
        future = asyncio.get_running_loop().create_future()
        self._waiter = (self._frame_id, future)
        self._unsolicited = 0
        try:
            await self._websocket.send_json({"id": self._frame_id, **payload})
            self.frames += 1
            return await future
        finally:
            if self._waiter is not None and self._waiter[1] is future:
                self._waiter = None

    async def command(self, payload: dict) -> Any:
        client = self._client
        category = client._category(payload)
        telemetry = current_telemetry()
        async with self._lock:
            if not self._authorized(telemetry):
                raise self._refuse(telemetry, category)
            started = time.perf_counter()
            telemetry.begin_ha_attempt(started)
            timed_out = False
            try:
                async with asyncio.timeout(self.settings.ha_timeout_seconds):
                    if (self._websocket is not None
                            and self._clock() - self._opened_at >= self.max_age_seconds):
                        self.discard("max_age")
                    if self._websocket is None:
                        await self._open(category)
                        if not self._authorized(telemetry):
                            raise self._refuse(telemetry, category)
                    message = await self._exchange(payload)
                if message.get("success"):
                    return message.get("result")
                error = message.get("error")
                error_code = str(error.get("code", "")).lower() if isinstance(error, dict) else ""
                if error_code in {"unauthorized", "forbidden"}:
                    self.discard("authorization_failure")
                    client._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                    raise AuthorizationError(
                        details=client._error_details(category, provider_response_received=True))
                status = 404 if error_code in {"404", "not_found"} else None
                client._set_error(ErrorCode.HA_API_ERROR)
                raise HomeAssistantApiError(
                    details=client._error_details(
                        category, status=status, provider_response_received=True))
            except (asyncio.TimeoutError, TimeoutError) as exc:
                timed_out = True
                self.discard("timeout")
                client._set_error(ErrorCode.HA_TIMEOUT)
                raise HomeAssistantTimeoutError(details=client._error_details(category)) from exc
            except asyncio.CancelledError:
                # The frame's result may still arrive: never reuse the connection.
                self.discard("cancelled")
                raise
            except aiohttp.WSServerHandshakeError as exc:
                self.discard("transport_error")
                status = int(exc.status)
                if status in {401, 403}:
                    client._set_error(ErrorCode.AUTHORIZATION_FAILURE)
                    # HAMCP-181 b2-A: the handshake failed before any frame.
                    raise AuthorizationError(
                        details=client._error_details(category, status=status),
                        call_not_sent=True,
                    ) from exc
                client._set_error(ErrorCode.HA_API_ERROR)
                raise HomeAssistantApiError(
                    details=client._error_details(category, status=status)) from exc
            except _HeldSessionEnded as exc:
                # The reader has already detached the connection, or the
                # handshake ended it here.
                self.discard(exc.reason)
                if exc.reason == "protocol_error":
                    client._set_error(ErrorCode.HA_API_ERROR)
                    raise HomeAssistantApiError(details={
                        **client._error_details(category, provider_response_received=True),
                        "reason": "malformed_response",
                    }) from None
                client._set_error(ErrorCode.HA_UNAVAILABLE)
                raise HomeAssistantUnavailableError(
                    details=client._error_details(category)) from None
            except (aiohttp.ClientConnectionError, OSError) as exc:
                self.discard("transport_error")
                client._set_error(ErrorCode.HA_UNAVAILABLE)
                raise HomeAssistantUnavailableError(
                    details=client._error_details(category)) from exc
            except (TypeError, ValueError, RecursionError) as exc:
                self.discard("protocol_error")
                client._set_error(ErrorCode.HA_API_ERROR)
                raise HomeAssistantApiError(details={
                    **client._error_details(category, provider_response_received=True),
                    "reason": "malformed_response",
                }) from exc
            except EngineeringServerError:
                # Mapped above; a non-authorization error result keeps the
                # connection.
                raise
            except Exception:
                # Any other failure leaves the connection in an unknown state.
                self.discard("transport_error")
                raise
            finally:
                client._record(started, category, timeout=timed_out)
