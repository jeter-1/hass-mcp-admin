"""HAMCP-591: native system health (``get_system_health``).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): B4, "System health: bounded subscription in the
WebSocket client, with a security section (ha_get_system_health stays either
way)"; B1, no personal field is returned; B8, the delegated twin stays. Q-A
approved the additive ``system_health`` row. The transport itself
(``read_system_health``) is tested against a loopback peer in
``tests/test_hamcp591_system_health_transport.py``; these tests read through
the session, the service and the tool.

Fixtures model Home Assistant Core 2026.11.3 ``system_health/info``
(``components/system_health/__init__.py``): the initial event's ``data``
maps each domain to ``{"info": {...}}`` (plus ``manage_url`` for some), a
failed domain's info is ``{"error": {...}}``, a pending value is ``{"type":
"pending"}`` and a date is ``{"type": "date", "value": ...}``; each
``update`` event resolves one pending value. Keys are the ones the
homeassistant, hassio and cloud ``system_health.py`` return. Everything is
synthetic; no live Home Assistant.
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import (  # noqa: E402
    BUDGET, ID_SECRET, SECRET, Base, SyntheticWebSocket,
)
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering import routing as tool_routing  # noqa: E402
from ha_mcp_engineering.clients import websocket as ws_module  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, GovernanceError, HomeAssistantApiError, HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission.routes import RETIRED_DELEGATED_READ_TOOLS, STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import configs, engine  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.helper_settings import contracts as helper_contracts  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

HEALTH = contracts.SYSTEM_HEALTH
COMMAND = "system_health/info"
PENDING = {"type": "pending"}
REPLY_KEYS = {"schema", "completeness", "partial_reasons", "redaction", "sources", "stream", "platform",
              "domain_status", "invalid_fields", "withheld_sections"}
# Values Core returns that are never returned natively.
NEEDLES = {
    "timezone": "Synthetic/Timezone-Needle",
    "config_dir": "/synthetic-config-dir-needle",
    "user": "synthetic-user-needle",
    "installed_addons": "Synthetic Addon Needle (1.0)",
    "subscription_expiration": "2027-01-01T00:00:00+00:00",
    "relayer_region": "synthetic-region-needle",
    "remote_server": "synthetic-remote-server-needle.example",
    "instance_id": "synthetic-instance-id-needle",
    "more_info": "https://synthetic-more-info-needle.example/status",
    "error": "synthetic-error-text-needle",
    "database_url": "sqlite:////synthetic-database-needle",
    "manage_url": "/synthetic-manage-url-needle",
}


def homeassistant_info():
    return {
        "installation_type": "Home Assistant OS", "version": "2026.11.3", "dev": False, "hassio": True,
        "virtualenv": False, "python_version": "3.13.9", "docker": True, "arch": "aarch64",
        "timezone": NEEDLES["timezone"], "os_name": "Linux", "os_version": "6.12.51-haos",
        "config_dir": NEEDLES["config_dir"], "user": NEEDLES["user"], "run_as_root": True,
    }


def hassio_info():
    return {
        "host_os": "Home Assistant OS 17.0", "update_channel": "stable", "supervisor_version": "supervisor-2026.11.2",
        "agent_version": "1.8.1", "docker_version": "28.3.3", "disk_total": 28.6, "disk_used": 9.5,
        "healthy": True, "supported": True, "host_connectivity": True, "supervisor_connectivity": True,
        "ntp_synchronized": True, "virtualization": "", "board": "rpi5-64",
        "supervisor_api": PENDING, "version_api": PENDING, "installed_addons": NEEDLES["installed_addons"],
    }


def cloud_info():
    return {
        "logged_in": True, "subscription_expiration": {"type": "date", "value": NEEDLES["subscription_expiration"]},
        "relayer_connected": True, "relayer_region": NEEDLES["relayer_region"], "remote_enabled": True,
        "remote_connected": True, "alexa_enabled": False, "google_enabled": True, "cloud_ice_servers_enabled": True,
        "remote_server": NEEDLES["remote_server"], "certificate_status": "ready",
        "instance_id": NEEDLES["instance_id"], "can_reach_cert_server": PENDING, "can_reach_cloud_auth": PENDING,
        "can_reach_cloud": PENDING,
    }


def initial(**domains):
    data = {
        "homeassistant": {"info": homeassistant_info()},
        "hassio": {"info": hassio_info(), "manage_url": NEEDLES["manage_url"]},
        "cloud": {"info": cloud_info()},
        "lovelace": {"info": {"dashboards": 3, "resources": 2, "mode": "storage"}},
        "recorder": {"info": {"oldest_recorder_run": {"type": "date", "value": "2026-11-01T00:00:00+00:00"},
                              "database_url": NEEDLES["database_url"]}},
    }
    data.update(domains)
    return {"type": "initial", "data": data}


def update(domain, key, data="ok", success=True):
    if success:
        return {"type": "update", "domain": domain, "key": key, "success": True, "data": data}
    return {"type": "update", "domain": domain, "key": key, "success": False, "error": data}


def updates():
    # async_check_can_reach_url: "ok", or a failed value with more_info.
    return [
        update("hassio", "supervisor_api"), update("hassio", "version_api"),
        update("cloud", "can_reach_cert_server"), update("cloud", "can_reach_cloud_auth"),
        update("cloud", "can_reach_cloud",
               {"type": "failed", "error": "unreachable", "more_info": NEEDLES["more_info"]}),
    ]


def stream(initial_event=None, events=None, finished=True):
    return {"initial": initial() if initial_event is None else initial_event,
            "updates": updates() if events is None else events, "finished": finished}


EXPECTED_PLATFORM = {
    "cloud": {"logged_in": True, "relayer_connected": True, "remote_enabled": True, "remote_connected": True,
              "alexa_enabled": False, "google_enabled": True, "certificate_status": "ready",
              "can_reach_cert_server": "ok", "can_reach_cloud_auth": "ok", "can_reach_cloud": "failed"},
    "hassio": {"host_os": "Home Assistant OS 17.0", "update_channel": "stable",
               "supervisor_version": "supervisor-2026.11.2", "agent_version": "1.8.1", "docker_version": "28.3.3",
               "disk_total": 28.6, "disk_used": 9.5, "healthy": True, "supported": True, "virtualization": "",
               "board": "rpi5-64", "ntp_synchronized": True, "host_connectivity": True,
               "supervisor_connectivity": True, "supervisor_api": "ok", "version_api": "ok"},
    "homeassistant": {"version": "2026.11.3", "installation_type": "Home Assistant OS", "dev": False,
                      "hassio": True, "docker": True, "virtualenv": False, "python_version": "3.13.9",
                      "os_name": "Linux", "os_version": "6.12.51-haos", "arch": "aarch64"},
    "other_domains": ["lovelace", "recorder"],
    "other_domains_total_count": 2,
    "other_domains_truncated": False,
}


class HealthSocket(SyntheticWebSocket):
    """The session's one system health call; ``command`` is never used."""

    async def read_system_health(self):
        self.calls.append(("subscription", COMMAND))
        if self.hook:
            self.hook(COMMAND)
        value = self.values[COMMAND]
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)


class HealthBase(Base):
    def setUp(self):
        super().setUp()
        self.values[COMMAND] = stream()
        self.socket = HealthSocket(self.values, self.calls)

    async def read(self, budget=BUDGET, factory=None):
        request = contracts.validate_list_arguments({}, HEALTH)
        return await service.get_system_health(request, session_factory=factory or self.factory,
                                               known_secrets=(SECRET, ID_SECRET), budget=budget,
                                               codec=CursorCodec(HEALTH.name))

    async def refused(self, reason, **kwargs):
        with self.assertRaises(GovernanceError) as error:
            await self.read(**kwargs)
        self.assertRefused(reason, error)

    def assertPartial(self, reply, reasons):
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial" if reasons else "complete", sorted(reasons)))


class ReplyTests(HealthBase):
    async def test_a_finished_stream_returns_the_kept_values_resolved(self):
        reply = await self.read()
        self.assertEqual(set(reply), REPLY_KEYS)
        self.assertEqual(reply["schema"], "system-health-v1")
        self.assertPartial(reply, set())
        self.assertEqual(reply["platform"], EXPECTED_PLATFORM)
        # Kept keys keep Core's allowlist order (disk_life_time is absent on this board).
        self.assertEqual(list(reply["platform"]["hassio"]),
                         [key for key in core.SYSTEM_HEALTH_KEYS["hassio"] if key in hassio_info()])
        self.assertEqual(reply["domain_status"], {"cloud": "ok", "hassio": "ok", "homeassistant": "ok"})
        self.assertEqual((reply["stream"], reply["invalid_fields"]), ("finished", []))
        self.assertEqual([(source["source"], source["status"]) for source in reply["sources"]],
                         [("system_health", core.COMPLETE)])
        self.assertEqual(self.calls, [("subscription", COMMAND)])

    async def test_withheld_values_never_appear(self):
        self.values[COMMAND]["updates"].append(update("cloud", "can_reach_cloud", {"msg": NEEDLES["error"]},
                                                      success=False))
        rendered = json.dumps(await self.read())
        for key, needle in NEEDLES.items():
            with self.subTest(key):
                self.assertNotIn(needle, rendered)
        for key in ("timezone", "config_dir", "user", "run_as_root", "installed_addons", "subscription_expiration",
                    "relayer_region", "remote_server", "instance_id", "cloud_ice_servers_enabled", "manage_url",
                    "dashboards", "oldest_recorder_run", "database_url", "more_info"):
            with self.subTest(key):
                self.assertNotIn(f'"{key}"', rendered)

    async def test_an_unfinished_stream_is_partial_with_pending_values(self):
        self.values[COMMAND] = stream(events=updates()[:2], finished=False)
        reply = await self.read()
        self.assertPartial(reply, {"stream_unfinished", "values_pending"})
        self.assertEqual(reply["stream"], "unfinished")
        self.assertEqual({key: reply["platform"]["cloud"][key] for key in
                          ("can_reach_cert_server", "can_reach_cloud_auth", "can_reach_cloud")},
                         dict.fromkeys(("can_reach_cert_server", "can_reach_cloud_auth", "can_reach_cloud"),
                                       "pending"))
        self.assertEqual(reply["platform"]["hassio"]["supervisor_api"], "ok")

    async def test_an_unfinished_stream_without_pending_values(self):
        self.values[COMMAND]["finished"] = False
        self.assertPartial(await self.read(), {"stream_unfinished"})

    async def test_a_value_still_pending_after_finish_is_partial(self):
        self.values[COMMAND] = stream(events=updates()[1:])
        reply = await self.read()
        self.assertPartial(reply, {"values_pending"})
        self.assertEqual(reply["platform"]["hassio"]["supervisor_api"], "pending")

    async def test_a_failed_update_is_a_failed_value_without_its_error(self):
        events = updates()
        events[0] = update("hassio", "supervisor_api", {"msg": NEEDLES["error"]}, success=False)
        reply = await self.read() if self.values.update({COMMAND: stream(events=events)}) is None else None
        self.assertPartial(reply, set())
        self.assertEqual(reply["platform"]["hassio"]["supervisor_api"], "failed")

    async def test_a_failed_domain_has_no_values(self):
        self.values[COMMAND] = stream(
            initial(cloud={"info": {"error": {"type": "failed", "error": "timeout"}}}), updates()[:2])
        reply = await self.read()
        self.assertPartial(reply, {"domain_failed"})
        self.assertEqual(reply["platform"]["cloud"], {})
        self.assertEqual(reply["domain_status"]["cloud"], "failed")
        self.assertNotIn("timeout", json.dumps(reply["platform"]))

    async def test_an_invalid_domain_is_named(self):
        for block in ("synthetic", {"info": "synthetic"}, {"info": None}, {}, {"info": ["version"]}):
            with self.subTest(block=block):
                self.values[COMMAND] = stream(initial(homeassistant=block))
                reply = await self.read()
                self.assertPartial(reply, {"field_drift"})
                self.assertEqual(reply["platform"]["homeassistant"], {})
                self.assertEqual(reply["domain_status"]["homeassistant"], "invalid")
                self.assertEqual(reply["invalid_fields"], ["homeassistant"])

    async def test_a_value_of_another_kind_is_omitted_and_named(self):
        for value in (["2026.11.3"], {"value": "2026.11.3"}, {"type": 7}, float("nan"), float("inf"),
                      float("-inf"), b"2026"):
            with self.subTest(value=value):
                event = initial()
                event["data"]["homeassistant"]["info"]["version"] = value
                self.values[COMMAND] = stream(event)
                reply = await self.read()
                self.assertPartial(reply, {"field_drift"})
                self.assertNotIn("version", reply["platform"]["homeassistant"])
                self.assertEqual(reply["invalid_fields"], ["homeassistant.version"])
                self.assertEqual(reply["domain_status"]["homeassistant"], "ok")

    async def test_typed_values_are_reduced_to_a_status(self):
        event = initial()
        info = event["data"]["homeassistant"]["info"]
        info["version"] = {"type": "date", "value": NEEDLES["subscription_expiration"]}
        info["arch"] = {"type": "failed", "error": "unreachable", "more_info": NEEDLES["more_info"]}
        info["os_name"] = {"type": "pending"}
        info["dev"] = None
        self.values[COMMAND] = stream(event)
        reply = await self.read()
        self.assertPartial(reply, {"values_pending"})
        values = reply["platform"]["homeassistant"]
        self.assertEqual((values["version"], values["arch"], values["os_name"], values["dev"]),
                         ("ok", "failed", "pending", None))

    async def test_absent_kept_keys_are_not_drift(self):
        event = initial()
        for domain in ("homeassistant", "hassio", "cloud"):
            event["data"][domain]["info"] = {}
        self.values[COMMAND] = stream(event, [])
        reply = await self.read()
        self.assertPartial(reply, set())
        self.assertEqual({domain: reply["platform"][domain] for domain in ("homeassistant", "hassio", "cloud")},
                         {"homeassistant": {}, "hassio": {}, "cloud": {}})

    async def test_an_absent_kept_domain_is_absent(self):
        event = initial()
        del event["data"]["hassio"], event["data"]["cloud"]
        self.values[COMMAND] = stream(event, [])
        reply = await self.read()
        self.assertPartial(reply, set())
        self.assertNotIn("hassio", reply["platform"])
        self.assertEqual(reply["domain_status"], {"homeassistant": "ok"})

    async def test_other_domains_are_capped_with_their_count(self):
        for count, truncated in ((contracts.MAX_OTHER_DOMAINS - 2, False), (contracts.MAX_OTHER_DOMAINS + 6, True)):
            with self.subTest(count=count):
                extra = {f"synthetic_{index:03d}": {"info": {}} for index in range(count - 2)}
                self.values[COMMAND] = stream(initial(**extra))
                reply = await self.read()
                platform = reply["platform"]
                self.assertEqual(platform["other_domains_total_count"], count)
                self.assertEqual(len(platform["other_domains"]), min(count, contracts.MAX_OTHER_DOMAINS))
                self.assertEqual(platform["other_domains"], sorted(platform["other_domains"]))
                self.assertIs(platform["other_domains_truncated"], truncated)
                self.assertPartial(reply, {"other_domains_truncated"} if truncated else set())

    async def test_exactly_the_cap_is_not_truncated(self):
        extra = {f"synthetic_{index:03d}": {"info": {}} for index in range(contracts.MAX_OTHER_DOMAINS - 2)}
        self.values[COMMAND] = stream(initial(**extra))
        reply = await self.read()
        self.assertEqual(reply["platform"]["other_domains_total_count"], contracts.MAX_OTHER_DOMAINS)
        self.assertIs(reply["platform"]["other_domains_truncated"], False)

    async def test_a_malformed_domain_name_is_dropped(self):
        for name in ("Synthetic", "synthetic domain", "a" * 65, "", "synthetic.domain", f"x{SECRET}"):
            with self.subTest(name=name):
                self.values[COMMAND] = stream(initial(**{name: {"info": {}}}))
                reply = await self.read()
                self.assertPartial(reply, {"malformed_domains"})
                self.assertEqual(reply["platform"]["other_domains"], ["lovelace", "recorder"])
                self.assertNotIn(name or '""', json.dumps(reply) if name else "")

    async def test_extra_block_and_initial_keys_are_drift_and_withheld(self):
        event = initial()
        event["data"]["homeassistant"]["synthetic"] = NEEDLES["error"]
        self.values[COMMAND] = stream(event)
        reply = await self.read()
        self.assertPartial(reply, {"field_drift"})
        self.assertEqual(reply["platform"], EXPECTED_PLATFORM)
        event = initial()
        event["synthetic"] = NEEDLES["error"]
        self.values[COMMAND] = stream(event)
        reply = await self.read()
        self.assertPartial(reply, {"field_drift"})
        self.assertNotIn(NEEDLES["error"], json.dumps(reply))

    async def test_update_drift(self):
        good = update("hassio", "supervisor_api")
        for event in (
            "synthetic", None, [good],
            {**good, "synthetic": 1},
            {**good, "type": "finish"},
            {**good, "success": 1},
            {key: value for key, value in good.items() if key != "data"},
            {**good, "domain": 7},
            {**good, "key": None},
            update("hassio", "supervisor_api", success=False) | {"data": "ok"},
            update("homeassistant", "version"),           # never pending
            update("hassio", "supervisor_api"),           # a second update for one value
            update("synthetic_absent", "version"),        # not a kept domain: ignored, not drift
            update("hassio", "installed_addons"),         # not a kept key: ignored, not drift
        ):
            with self.subTest(event=event):
                self.values[COMMAND] = stream(events=[*updates(), event])
                reply = await self.read()
                ignored = type(event) is dict and event.get("domain") == "synthetic_absent" or (
                    type(event) is dict and event.get("key") == "installed_addons")
                self.assertPartial(reply, set() if ignored else {"field_drift"})
                self.assertEqual(reply["platform"], EXPECTED_PLATFORM)

    async def test_an_update_for_a_failed_domain_is_drift(self):
        self.values[COMMAND] = stream(
            initial(cloud={"info": {"error": {"type": "failed", "error": "unknown"}}}))
        reply = await self.read()
        self.assertPartial(reply, {"domain_failed", "field_drift"})
        self.assertEqual(reply["platform"]["cloud"], {})

    async def test_an_update_value_of_another_kind_is_omitted(self):
        events = updates()
        events[0] = update("hassio", "supervisor_api", ["ok"])
        self.values[COMMAND] = stream(events=events)
        reply = await self.read()
        self.assertPartial(reply, {"field_drift"})
        self.assertNotIn("supervisor_api", reply["platform"]["hassio"])
        self.assertEqual(reply["invalid_fields"], ["hassio.supervisor_api"])

    async def test_a_result_of_another_shape_refuses(self):
        for raw in (None, [], "synthetic", {}, {"initial": initial(), "updates": []},
                    {"initial": initial(), "updates": [], "finished": True, "synthetic": 1},
                    {"initial": initial(), "updates": (), "finished": True},
                    {"initial": initial(), "updates": [], "finished": 1},
                    {"initial": [], "updates": [], "finished": True},
                    {"initial": {"type": "initial"}, "updates": [], "finished": True},
                    {"initial": {"type": "initial", "data": []}, "updates": [], "finished": True}):
            with self.subTest(raw=raw):
                self.values[COMMAND] = raw
                await self.refused("sources_unavailable")

    async def test_transport_failures_refuse_without_their_text(self):
        for error in (HomeAssistantTimeoutError(), HomeAssistantUnavailableError(),
                      HomeAssistantApiError(NEEDLES["error"]), AuthorizationError(), ValueError(NEEDLES["error"])):
            with self.subTest(error=type(error).__name__):
                self.values[COMMAND] = error
                with self.assertRaises(GovernanceError) as found:
                    await self.read()
                self.assertRefused("sources_unavailable", found)
                self.assertNotIn(NEEDLES["error"], json.dumps(found.exception.details))

    async def test_an_oversized_reply_refuses(self):
        await self.refused("sources_unavailable", budget=200)

    async def test_known_secrets_are_redacted_and_long_text_is_shortened(self):
        event = initial()
        event["data"]["hassio"]["info"]["board"] = f"board {SECRET}"
        event["data"]["hassio"]["info"]["host_os"] = "x" * (contracts.MAX_TEXT + 50)
        self.values[COMMAND] = stream(event)
        reply = await self.read()
        self.assertPartial(reply, {"redacted_by_policy", "truncated_text"})
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)

    async def test_no_kept_value_is_redacted_by_name(self):
        # The sanitizer judges values and key names; none of the kept names
        # is withheld for its name alone.
        reply = await self.read()
        self.assertEqual(reply["redaction"], {"redacted_field_count": 0, "categories": [],
                                              "truncated_field_count": 0})

    async def test_only_the_contracts_reasons_reach_the_reply(self):
        def factory(reads):
            session = self.factory(reads)
            read = session.system_health

            async def drifted():
                result = await read()
                return dataclasses.replace(result, partial=(*result.partial, "duplicate_rows", "item_failures"))
            session.system_health = drifted
            return session
        self.assertPartial(await self.read(factory=factory), set())


    async def test_the_service_names_drift_from_invalid_values_itself(self):
        # core_reads also reports this drift; each layer is checked alone.
        def factory(reads):
            session = self.factory(reads)
            read = session.system_health

            async def undrifted():
                result = await read()
                return dataclasses.replace(result, status=core.COMPLETE, partial=())
            session.system_health = undrifted
            return session
        invalid_value = initial()
        invalid_value["data"]["homeassistant"]["info"]["version"] = ["2026.11.3"]
        for event in (initial(homeassistant={"info": "synthetic"}), invalid_value):
            with self.subTest(event=event["data"]["homeassistant"]):
                self.values[COMMAND] = stream(event)
                reply = await self.read(factory=factory)
                self.assertPartial(reply, {"field_drift"})
                self.assertEqual(len(reply["invalid_fields"]), 1)

class TwinParityTests(HealthBase):
    """With no value left pending, the native ``platform`` is the twin's.

    The twin's answers were recorded from the shipped code before 2.21.0
    removed it (see the fixture's ``provenance``).
    """

    TWIN = json.loads((ROOT / "tests/fixtures/hamcp591/system_health_twin.json").read_text(encoding="utf-8"))

    def resolved(self, event):
        for domain, key in (("hassio", "supervisor_api"), ("hassio", "version_api"),
                            ("cloud", "can_reach_cert_server"), ("cloud", "can_reach_cloud_auth"),
                            ("cloud", "can_reach_cloud")):
            info = event["data"].get(domain, {}).get("info", {})
            if "error" not in info:
                # A failed domain's info is Core's {"error": ...} alone.
                info[key] = "ok"
        return event

    def test_the_kept_keys_and_cap_are_the_twins(self):
        self.assertEqual({domain: tuple(keys) for domain, keys in core.SYSTEM_HEALTH_KEYS.items()},
                         {domain: tuple(keys) for domain, keys in self.TWIN["platform_keys"].items()})
        self.assertEqual(contracts.MAX_OTHER_DOMAINS, self.TWIN["other_domains_cap"])

    async def test_parity(self):
        typed = self.resolved(initial())
        typed["data"]["homeassistant"]["info"]["arch"] = {"type": "failed", "error": "x"}
        typed["data"]["homeassistant"]["info"]["os_name"] = {"type": "date", "value": "2026-11-01"}
        for label, event in (
            ("default", self.resolved(initial())),
            ("typed", typed),
            ("many others", self.resolved(initial(**{f"synthetic_{i:03d}": {"info": {}} for i in range(80)}))),
            ("failed domain", self.resolved(initial(cloud={"info": {"error": {"type": "failed",
                                                                             "error": "timeout"}}}))),
            ("only others", {"type": "initial", "data": {"lovelace": {"info": {}}}}),
        ):
            with self.subTest(label):
                self.values[COMMAND] = stream(event, [])
                reply = await self.read()
                self.assertEqual(reply["platform"], self.TWIN["platform"][label])

    def test_every_twin_platform_key_is_returned(self):
        expected = {*self.TWIN["platform_keys"], "other_domains", "other_domains_total_count", "other_domains_truncated"}
        self.assertEqual(set(EXPECTED_PLATFORM), expected)


class AuthorityTests(HealthBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        self.core.unavailable = {core.BASIC_WEBSOCKET}
        await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        def bump(command):
            self.core.generation += 1
        self.socket.hook = bump
        await self.refused("authority_unavailable")

    async def test_the_session_declares_only_the_one_read(self):
        declared = []

        def factory(reads):
            declared.append(reads)
            return self.factory(reads)
        await self.read(factory=factory)
        self.assertEqual(declared, [("system_health",)])

    async def test_an_undeclared_read_refuses_before_dispatch(self):
        for reads in (("entity_registry",), ()):
            with self.subTest(reads=reads), self.assertRaises(core.CoreReadError) as error:
                await self.factory(reads).system_health()
            self.assertEqual(error.exception.reason, "invalid_arguments")
        self.assertEqual(self.calls, [])

    async def test_no_other_session_read_dispatches_the_subscription(self):
        session = self.factory(("system_health",))
        for call in (lambda: session.info("system_health"), lambda: session.listed("system_health"),
                     lambda: session.inventory("system_health")):
            with self.assertRaises(core.CoreReadError) as error:
                await call()
            self.assertEqual(error.exception.reason, "invalid_arguments")
        self.assertEqual(self.calls, [])


class ArgumentTests(unittest.TestCase):
    def test_no_argument_is_accepted(self):
        self.assertEqual(contracts.validate_list_arguments({}, HEALTH).filters, ())
        for arguments in ({"limit": 5}, {"cursor": ""}, {"domain": "cloud"}, {"entity_id": "light.a"}, None, []):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError) as error:
                contracts.validate_list_arguments(arguments, HEALTH)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})

    def test_the_contract_is_closed(self):
        # HAMCP-747: optional filters; the radios' reads are opened only
        # with include_radios=true (tests/test_hamcp747_thread_health.py), and
        # detail/cursor page Matter nodes (tests/test_hamcp747_matter_health.py).
        # HAMCP-675 A3: entry_id picks a Z-Wave or Zigbee config entry.
        self.assertEqual((HEALTH.reads, HEALTH.requirements, HEALTH.paged),
                         (("system_health",), (core.BASIC_WEBSOCKET,), False))
        self.assertEqual([(rule.name, rule.required, rule.boolean) for rule in HEALTH.filters],
                         [("include_radios", False, True), ("radio", False, False), ("entry_id", False, False),
                          ("detail", False, False), ("cursor", False, False)])
        self.assertEqual(HEALTH.partial_reasons, {
            "field_drift", "malformed_domains", "stream_unfinished", "values_pending", "domain_failed",
            "other_domains_truncated", "redacted_by_policy", "truncated_text",
            "radios_partial", "radios_admin_required", "radios_truncated"})


class ToolTests(HealthBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def health(self, **arguments):
        return json.loads(await tool_module.registered_system_health_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.health()
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"],
                          "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual(response["warnings"], [])
        self.assertEqual(response["data"]["platform"], EXPECTED_PLATFORM)
        self.assertEqual(self.telemetry.result_status, "success")

    async def test_partial_results_warn(self):
        self.values[COMMAND] = stream(events=[], finished=False)
        response = await self.health()
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._HEALTH_PARTIAL]))
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        for arguments in ({needle: 1}, {"limit": 1}, {"domain": needle}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_system_health_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "native_list_policy_allows_read", return_value=False) as allowed:
            response = await self.health()
        allowed.assert_called_once_with(HEALTH.name)
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            response = await self.health()
        self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])

    async def test_a_transport_failure_is_a_closed_refusal(self):
        self.values[COMMAND] = HomeAssistantApiError(NEEDLES["error"])
        rendered = await tool_module.registered_system_health_tool().run({})
        self.assertEqual(json.loads(rendered)["details"], {"reason": "sources_unavailable"})
        self.assertNotIn(NEEDLES["error"], rendered)


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_system_health_tool()
        self.assertEqual(tool.name, HEALTH.name)
        # HAMCP-747: four optional parameters, all strict; A2 adds matter,
        # detail and the shared 2048-character list cursor; A3 adds zwave,
        # zigbee and entry_id (a config entry id).
        self.assertEqual(tool.parameters["properties"], {
            "include_radios": {"anyOf": [{"type": "boolean"}, {"type": "null"}], "default": None,
                               "title": "Include Radios"},
            "radio": {"anyOf": [{"enum": ["thread", "matter", "zwave", "zigbee"], "type": "string"}, {"type": "null"}],
                      "default": None, "title": "Radio"},
            "detail": {"anyOf": [{"enum": ["summary", "nodes"], "type": "string"}, {"type": "null"}],
                       "default": None, "title": "Detail"},
            "cursor": {"default": "", "maxLength": 2048, "title": "Cursor", "type": "string"},
            "entry_id": {"anyOf": [{"maxLength": 64, "pattern": "^[0-9A-Za-z]+$", "type": "string"},
                                   {"type": "null"}], "default": None, "title": "Entry Id"},
        })
        self.assertNotIn("required", tool.parameters)
        self.assertFalse(tool.parameters["additionalProperties"])
        annotations = tool.annotations
        # Open world: Core's callbacks probe the cloud and version servers,
        # as the twin discloses.
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, True))
        description = " ".join(tool.description.split())
        self.assertIn("Read-only", description)
        self.assertIn("Changes nothing", description)
        self.assertIn("reach the Home Assistant Cloud and version servers", description)
        # The other native reads stay closed world.
        self.assertIs(tool_module.registered_zones_tool().annotations.openWorldHint, False)

    def test_registered_routed_and_cataloged(self):
        name = HEALTH.name
        self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertIn(name, routing.NATIVE_LIST_TOOLS)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name], routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertTrue(routing.native_list_policy_allows_read(name))
        policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("system_health_read_v2", "read", "none", "none"))
        entry = capabilities.capability_for_tool(name)
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "system_health_read_v2"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                         ("none", HEALTH.profile, "engineering"))
        self.assertIn("open world, disclosed", matrix["security_justification"])
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS[name], (core.BASIC_WEBSOCKET,))

    def test_cursor_audit_entry(self):
        # HAMCP-747 A2 adds the Matter node-page cursor (D60b J-A3): audit keeps
        # only cursor_present, and the schema caps the cursor at 2048 characters.
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS[HEALTH.name], ("cursor",))
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS[HEALTH.name], 2048)
        self.assertNotIn(HEALTH.name, tool_routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool(HEALTH.name)
        other_capability = next(capability for capability in routing.ProviderCapability
                                if capability != routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        weakened = {
            "other_capability": {"capability": other_capability},
            "unavailable_route": {"route": routing.CapabilityRoute.UNAVAILABLE},
            "other_provider": {"preferred_provider": "ha_mcp"},
            "fallback_provider": {"fallback_providers": ("ha_mcp",)},
            "direct_fallback": {"explicit_direct_fallback_allowed": True},
        }
        for label, change in weakened.items():
            decision = dataclasses.replace(allowed, **change)
            with self.subTest(change=label), patch.object(routing, "routing_for_tool", return_value=decision):
                self.assertFalse(routing.native_list_policy_allows_read(HEALTH.name))

    def test_the_delegated_twin_is_retired(self):
        # HAMCP-897: get_system_health is the one read of the system health.
        rows = [row["tool"] for row in capabilities.CAPABILITY_PROVIDER_MATRIX]
        self.assertNotIn("ha_get_system_health", rows)
        self.assertIn(HEALTH.name, rows)
        self.assertIn("ha_get_system_health", RETIRED_DELEGATED_READ_TOOLS)


class CoreRowTests(unittest.TestCase):
    """Q-A: the row is additive and native search never issues it."""

    def test_the_new_row(self):
        read = core.READS["system_health"]
        self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape),
                         ("websocket", COMMAND, core.BASIC_WEBSOCKET, False, "subscription"))
        self.assertEqual(read.command, ws_module.SYSTEM_HEALTH_COMMAND)
        self.assertNotIn("system_health", core.WHOLE_ROWS)
        self.assertNotIn("system_health", core.ROW_FIELDS)
        # The only subscription row.
        self.assertEqual([name for name, row in core.READS.items() if row.shape == "subscription"], ["system_health"])

    def test_native_search_and_helper_settings_never_declare_the_row(self):
        reads = set()
        for size in range(1, len(configs.CONFIG_TYPES) + 1):
            for types in itertools.combinations(configs.CONFIG_TYPES, size):
                for query in ("synthetic", "light.synthetic_a"):
                    request = configs.ConfigRequest(query, False, types, 10, 0)
                    reads |= set(configs.reads_for(request)) | set(engine.reads_for(None, request))
        reads |= set(helper_contracts.reads_for(helper_contracts.validate_arguments({})))
        self.assertTrue(reads)
        self.assertNotIn("system_health", reads)
        package = Path(core.__file__).resolve().parent.parent
        for path in sorted([*(package / "search").glob("*.py"), *(package / "helper_settings").glob("*.py")]):
            if path.name in ("core_contracts.py", "core_reads.py"):
                continue
            with self.subTest(path=path.name):
                self.assertNotIn('"system_health"', path.read_text(encoding="utf-8"))

    def test_the_domain_pattern(self):
        for name in ("cloud", "a", "a" * 64, "synthetic_2"):
            self.assertIsNotNone(core.SYSTEM_HEALTH_DOMAIN.fullmatch(name))
        for name in ("", "a" * 65, "Cloud", "cloud ", "cloud.x", "cloud\n"):
            self.assertIsNone(core.SYSTEM_HEALTH_DOMAIN.fullmatch(name))

    def test_health_values(self):
        invalid = core_reads.INVALID
        for value, expected in (
            ("text", "text"), ("", ""), (True, True), (False, False), (0, 0), (-3, -3), (1.5, 1.5), (None, None),
            ({"type": "pending"}, "pending"), ({"type": "failed", "error": "x"}, "failed"),
            ({"type": "date", "value": "x"}, "ok"), ({"type": "ok"}, "ok"),
            ({}, invalid), ({"type": None}, invalid), ({"type": 1}, invalid), ([], invalid), ((), invalid),
            (float("nan"), invalid), (float("inf"), invalid), (float("-inf"), invalid), (b"x", invalid),
        ):
            with self.subTest(value=value):
                result = core_reads._health_value(value)
                if expected is invalid:
                    self.assertIs(result, invalid)
                else:
                    self.assertEqual((type(result), result), (type(expected), expected))

    def test_the_projection_reports_its_own_drift(self):
        # The service also names invalid values; each layer is checked alone.
        # The homeassistant domain has no update, so no other drift is reported.
        invalid_value = initial()
        invalid_value["data"]["homeassistant"]["info"]["version"] = ["2026.11.3"]
        for event in (initial(homeassistant={"info": "synthetic"}), invalid_value):
            with self.subTest(event=event["data"]["homeassistant"]):
                result = core_reads.project_system_health(stream(event))
                self.assertEqual((result.status, result.partial), (core.PARTIAL, ("field_drift",)))

    def test_an_update_of_another_shape_is_not_applied(self):
        good = update("hassio", "supervisor_api")
        for event in ({**good, "synthetic": 1}, {**good, "error": "x"},
                      {key: value for key, value in good.items() if key != "data"},
                      update("hassio", "supervisor_api", success=False) | {"data": "ok"}):
            with self.subTest(event=event):
                result = core_reads.project_system_health(stream(events=[event]))
                self.assertEqual(result.partial, ("field_drift",))
                self.assertEqual(result.value["platform"]["hassio"]["supervisor_api"], "pending")
        result = core_reads.project_system_health(stream(events=[good]))
        self.assertEqual((result.partial, result.value["platform"]["hassio"]["supervisor_api"]), ((), "ok"))

    def test_the_projection_is_read_only(self):
        result = core_reads.project_system_health(stream())
        self.assertEqual(result.status, core.COMPLETE)
        with self.assertRaises(TypeError):
            result.value["platform"]["cloud"]["logged_in"] = False
        with self.assertRaises(TypeError):
            result.value["domains"]["cloud"] = "failed"


if __name__ == "__main__":
    unittest.main()
