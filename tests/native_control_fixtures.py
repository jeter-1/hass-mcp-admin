"""Shared synthetic Home Assistant for the native fan, power and helper controls (HAMCP-638).

``FakeHomeAssistant`` replaces the three ha-mcp tool fakes the typed-control
tests used.  It offers the two clients the native provider takes:

* ``rest``: ``request("GET", "/states/<entity_id>")`` returns the entity state;
* ``ws``: ``command({"type": "get_services"})`` and one closed
  ``command({"type": "call_service", ...})``.

Everything is synthetic.  No endpoint, token or household entity exists.  The
fake applies a service call to its own state through ``effect`` so the real
readback path runs against it.  ``mode`` selects how the single write ends:

``success``        the effect is applied and the call returns
``ack_only``       the call returns but nothing changes (Core accepted, no effect)
``timeout``        the effect is applied, then the client raises a timeout
``lost``           the effect is applied, then the client raises unavailable
``rejected``       Core answers with an error; nothing changes
``missing_service``  get_services lacks the service (the write is never reached)
``not_sent``       the client proves the frame was never written
``api_unanswered`` an API error after the write with no proof Core answered
``denied_unanswered``  an authorization error after the write, frame state unproven
``transport``      (alias ``malformed``) an unclassified TypeError leaves the client after the write

``before`` is an async hook called with the operation name (``get_state``,
``get_services`` or ``call_service``) before that operation runs, so a test can
change the world at an exact point.  ``calls`` is a list of ``(operation, arg)``.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import uuid

from ha_mcp_engineering.errors import (
    AuthorizationError, EntityNotFoundError, HomeAssistantApiError,
    HomeAssistantTimeoutError, HomeAssistantUnavailableError,
)

FAN_SERVICES = ("turn_on", "turn_off", "set_percentage", "toggle", "increase_speed")
HELPER_SERVICES = {
    "input_boolean": ("turn_on", "turn_off", "toggle"),
    "input_select": ("select_option", "select_next"),
    "input_number": ("set_value", "increment", "decrement"),
    "input_text": ("set_value",),
    "input_datetime": ("set_datetime",),
    "input_button": ("press",),
    "counter": ("increment", "decrement", "reset", "set_value"),
    "timer": ("start", "pause", "cancel", "finish", "change"),
}
SECRET = "synthetic-private-exception-text"


def default_services():
    table = {"fan": {name: {} for name in FAN_SERVICES},
             "light": {name: {} for name in ("turn_on", "turn_off", "toggle")},
             "switch": {name: {} for name in ("turn_on", "turn_off", "toggle")},
             "lock": {"unlock": {}, "lock": {}}}
    table.update({domain: {name: {} for name in names} for domain, names in HELPER_SERVICES.items()})
    return table


def default_effect(payload, state):
    """Apply one call_service payload to one state dict, like the real domains."""
    domain, service = payload["domain"], payload["service"]
    data = payload.get("service_data", {})
    attributes = state.setdefault("attributes", {})
    if service in ("turn_on", "turn_off") and domain in ("fan", "light", "switch", "input_boolean"):
        percentage = data.get("percentage")
        state["state"] = "off" if service == "turn_off" or percentage == 0 else "on"
        if domain == "fan":
            attributes["percentage"] = 0 if state["state"] == "off" else (
                percentage if percentage is not None else 50)
    elif domain == "fan" and service == "set_percentage":
        percentage = data["percentage"]
        state["state"] = "off" if percentage == 0 else "on"
        attributes["percentage"] = percentage
    elif service == "set_value":
        state["state"] = str(data["value"])
    elif service == "select_option":
        state["state"] = data["option"]
    elif service == "set_datetime":
        state["state"] = data.get("datetime") or data.get("date") or data.get("time")
    elif service in ("reset",):
        state["state"] = "0"
    elif service == "increment":
        state["state"] = str(int(state["state"]) + 1)
    elif service == "decrement":
        state["state"] = str(int(state["state"]) - 1)
    elif service == "press":
        state["state"] = "2026-09-16T12:00:00+00:00"
    elif domain == "timer":
        state["state"] = {"start": "active", "pause": "paused",
                          "cancel": "idle", "finish": "idle"}[service]


class FakeRest:
    def __init__(self, home):
        self.home = home

    async def request(self, method, path, *args, **kwargs):
        text = str(path)
        if method != "GET" or not text.startswith("/states/"):
            raise AssertionError("unrelated REST call: " + method + " " + text)
        entity_id = text.removeprefix("/states/")
        self.home.calls.append(("get_state", entity_id))
        if self.home.before:
            await self.home.before("get_state")
        if self.home.read_error is not None:
            raise self.home.read_error
        if entity_id not in self.home.states:
            raise EntityNotFoundError()
        return deepcopy(self.home.states[entity_id])


class FakeWebSocket:
    def __init__(self, home):
        self.home = home

    async def command(self, payload):
        home = self.home
        kind = payload.get("type")
        if kind not in ("get_services", "call_service"):
            raise AssertionError("unrelated WebSocket command: " + str(kind))
        home.calls.append((kind, deepcopy(payload)))
        await home.enter(kind)
        if kind == "get_services":
            if home.services_error is not None:
                raise home.services_error
            if home.mode == "missing_service":
                return {domain: {} for domain in home.services}
            return deepcopy(home.services)
        home.writes += 1
        home.sent.append(deepcopy(payload))
        home.assert_closed(payload)
        mode = home.mode
        if mode == "not_sent":
            raise AuthorizationError(details={"endpoint_category": "call_service"}, call_not_sent=True)
        if mode == "rejected":
            raise HomeAssistantApiError(details={"endpoint_category": "call_service",
                                                 "provider_response_received": True})
        if mode == "api_unanswered":
            raise HomeAssistantApiError(details={"endpoint_category": "call_service"})
        if mode == "denied_unanswered":
            raise AuthorizationError(details={"endpoint_category": "call_service"})
        target = home.states[payload["target"]["entity_id"]]
        if mode != "ack_only":
            home.effect(payload, target)
            target["last_updated"] = "synthetic-revision-%d" % (home.writes + 1)
        if mode == "timeout":
            raise HomeAssistantTimeoutError(SECRET)
        if mode == "lost":
            raise HomeAssistantUnavailableError(SECRET)
        if mode in ("transport", "malformed"):
            raise TypeError(SECRET)
        return []


class FakeHomeAssistant:
    def __init__(self, states=None, services=None, effect=default_effect):
        self.states = {key: deepcopy(value) for key, value in (states or {}).items()}
        self.services = services if services is not None else default_services()
        self.effect = effect
        self.calls = []
        self.sent = []
        self.writes = 0
        self.mode = "success"
        self.before = None
        self.hooks = {}
        self.read_error = None
        self.services_error = None
        self.rest = FakeRest(self)
        self.ws = FakeWebSocket(self)

    async def enter(self, operation):
        """Run the ``before`` hook and any ``at`` hooks due on this operation."""
        count = sum(1 for call in self.calls if call[0] == operation)
        for key, callback in list(self.hooks.items()):
            if key == (operation, count):
                del self.hooks[key]
                result = callback()
                if hasattr(result, "__await__"):
                    await result
        if self.before:
            await self.before(operation)

    def at(self, operation, number, callback):
        """Run ``callback`` once, as the ``number``th ``operation`` begins (1-based).

        A control makes these reads before its one write: ``get_services``,
        ``get_state``, ``get_services``, ``get_state``, ``get_state``, then
        ``call_service`` and one readback.  The second ``get_services`` is the
        start of the pre-dispatch revalidation, the last read before the write.
        """
        self.hooks[(operation, number)] = callback

    def provider(self, cls):
        """A family provider (FanProvider, PowerProvider, HelperProvider) on this fake."""
        return cls(self.rest, self.ws)

    def assert_closed(self, payload):
        """The closed shape: type, domain, service, one entity target, optional data."""
        assert set(payload) <= {"type", "domain", "service", "target", "service_data"}, payload
        assert set(payload["target"]) == {"entity_id"}, payload
        assert isinstance(payload["target"]["entity_id"], str), payload

    @property
    def reads(self):
        return [call for call in self.calls if call[0] == "get_state"]

    def add_fan(self, entity_id="fan.synthetic", state="off", percentage=0, features=49):
        self.states[entity_id] = {"entity_id": entity_id, "state": state,
                                  "attributes": {"percentage": percentage, "supported_features": features},
                                  "last_updated": "synthetic-revision-1"}

    def add_switch(self, entity_id="switch.synthetic", state="on"):
        self.states[entity_id] = {"entity_id": entity_id, "state": state, "attributes": {},
                                  "last_updated": "synthetic-revision-1"}

    def add_helper(self, entity_id, state, **attributes):
        self.states[entity_id] = {"entity_id": entity_id, "state": state, "attributes": attributes,
                                  "last_updated": "synthetic-revision-1"}


class SignedCore:
    """Synthetic signed Core applicability for the typed controls.

    The three controls dispatch only on a signed route (S2 A): a new command
    never takes the legacy ha-mcp branch.  ``allowed``, ``version`` and
    ``generation`` let a test retire or move the authority at an exact point.
    """

    def __init__(self, version="2026.9.2"):
        from ha_mcp_engineering.ha_core_readmission.typed_operations import operation_profile
        self.profiles = {operation_profile(f).capability_id for f in ("power", "fan", "helper_value")}
        self.allowed = True
        self.version = version
        self.generation = 1
        self.leases = set()
        self.commits = set()

    async def reconcile_once(self, trigger):
        return None

    def route_status(self, requirements):
        return {"available": self.allowed and bool(self.profiles.intersection(requirements))}

    def acquire(self, requirements, **kwargs):
        expected = kwargs.get("expected_core_version")
        if not self.allowed or expected not in (None, self.version):
            return None
        token = SimpleNamespace(nonce=uuid.uuid4().hex, generation=self.generation,
                                core_version=self.version, capability_ids=tuple(requirements))
        token.key = id(token)
        self.leases.add(token.key)
        return token

    def consume(self, token):
        if token.key not in self.leases or not self.allowed:
            return None
        self.leases.remove(token.key)
        self.commits.add(token.key)
        return token

    def revalidate(self, token, commit):
        return (self.allowed and token is commit and token.key in self.commits
                and token.generation == self.generation)

    def release(self, token):
        self.leases.discard(token.key)

    def finish(self, token):
        self.commits.discard(token.key)
