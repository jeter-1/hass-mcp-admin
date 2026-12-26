"""HAMCP-860/857 (release 2.21.0, A2): both add-on restarts are native.

- a new restart of any add-on, and of Engineering itself, plans and runs
  through Supervisor, whatever ha-mcp address is configured;
- start, stop, update and options stay refused, with no request and no plan;
- a restart plan stored with the ha-mcp provider is never moved to Supervisor;
- the plan tool refuses an argument it does not offer, without repeating it,
  and its audit row holds the closed A2.2 fields only;
- ``native_addon_holds`` counts every lasting hold of a native add-on
  operation, restarts included, and does not change ``status``;
- the exact shipped beta.25 and beta.24 code opens the restart records of this
  version, sends nothing and keeps every lock at least as long.

Every add-on, slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

import httpx  # noqa: E402
from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402

from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3.models import MAX_EXECUTION_EVENTS  # noqa: E402
from ha_mcp_engineering.f3.persistence import (  # noqa: E402
    RECOVERY_CLAIM_BOUND,
    RECOVERY_DROPPED_CODE_PREFIX,
    append_execution_event,
    consecutive_recovery_claims,
)
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime  # noqa: E402
from ha_mcp_engineering.governance import GOVERNANCE  # noqa: E402
from ha_mcp_engineering.governance import operational_lifecycle  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
)
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    TERMINAL_TASK_STATES,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.tools import governance as governance_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

from tests.support.process_isolation import restore_after_class  # noqa: E402
from tests.test_beta_observability import preserve_create_application_state  # noqa: E402
from tests.test_ha_core_capability_auto_readmission import (  # noqa: E402
    _evidence as core_capability_evidence,
    _snapshot as core_snapshot,
)
from tests.test_hamcp476_automation_run_counts import (  # noqa: E402
    settings as gateway_settings,
)
from tests.test_hamcp809_793_r1_fixes import app_settings  # noqa: E402
from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    RUNTIME,
    SELF,
    UPSTREAM_SLUG,
    gateway,
    info,
    self_record,
)
from tests.test_hamcp809_addon_restart_service import (  # noqa: E402
    _ServiceHarness,
    _with_f3,
)
from tests.test_hamcp860_native_app_inventory import no_core_lease  # noqa: E402

NAME = "create_addon_restart_plan"
SLUG = "core_vlc"
ADDON_CAPABILITIES = (
    "restart_installed_home_assistant_addon",
    "restart_engineering_addon_self",
    "start_installed_home_assistant_addon",
    "stop_installed_home_assistant_addon",
    "update_installed_home_assistant_addon",
    "set_installed_home_assistant_addon_options",
)
# The ha-mcp address, as the add-on option may hold it.
ADDRESSES = {
    "none": "",
    "an add-on": "http://abcd1234-ha-mcp-synthetic:9583/private_synthetic",
    "an address": "http://192.0.2.10:9583/private_synthetic",
}
ACK = {"installed_version": "1.0.0", "latest_version": "1.1.0",
       "version_relation": "newer"}
# The tag commits of v2.4.2-beta.24 and v2.4.2-beta.25.
SHIPPED = {
    "beta24": "713e6c03259868ab58eb477728c16462e6c64984",
    "beta25": "5cbc80f9f23b69f0ef5c030bad16e6878cf4088c",
}
NEEDLE = "zzneedle-hamcp860"


class _F3Harness(_ServiceHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.supervisor.self_record = self_record()
        self.supervisor.addons[UPSTREAM_SLUG] = info(UPSTREAM_SLUG)

    def lifecycle(self, supervisor=None):
        return gateway(supervisor or self.supervisor, legacy=self.legacy,
                       runtime=RUNTIME)

    async def f3(self, lifecycle=None):
        lifecycle = lifecycle or self.lifecycle()
        service = _with_f3(self, self.service(lifecycle), lifecycle)
        await service.f3_runtime.recover_once("startup")
        return service


class NativeRestartTests(_F3Harness):
    async def test_every_restart_is_sent_once_through_supervisor(self):
        # The add-on that serves ha-mcp is an ordinary target now.
        for slug, post in (
            (SLUG, ("/addons/{}/restart", (SLUG,))),
            (UPSTREAM_SLUG, ("/addons/{}/restart", (UPSTREAM_SLUG,))),
            ("self", ("/addons/self/restart", ())),
        ):
            with self.subTest(slug=slug):
                service = await self.f3()
                self.supervisor.requests.clear()
                created = await service.create_addon_restart_plan(addon_slug=slug)
                stored = self.repository.get(created["plan"]["plan_id"])
                self.assertEqual(stored.operational.provider, sa.PROVIDER_ID)
                plan = await self.grant(service, created)
                result = await service.apply(plan["plan_id"], plan["plan_hash"])
                self.assertIs(result["provider_dispatch_occurred"], True, result)
                self.assertEqual(self.supervisor.posts, [post])
                self.assertEqual(self.legacy.calls, [])

    async def test_the_locks_name_the_target_and_not_ha_mcp(self):
        service = await self.f3()
        seen = []
        acquire = service.f3_runtime.locks.acquire

        async def spy(*args, **kwargs):
            handle = await acquire(*args, **kwargs)
            seen.extend(service.f3_runtime.locks.records())
            return handle

        created = await service.create_addon_restart_plan(addon_slug=SLUG)
        plan = await self.grant(service, created)
        with mock.patch.object(service.f3_runtime.locks, "acquire", spy):
            await service.apply(plan["plan_id"], plan["plan_hash"])
        # The shared key is the label of the provider, not an add-on.
        self.assertEqual(
            {(row.key, str(row.mode).lower()) for row in seen
             if row.key.startswith("addon:")},
            {(f"addon:{SLUG}", "exclusive"),
             ("addon:home-assistant-supervisor", "shared")},
        )

    async def test_a_plan_stored_with_ha_mcp_is_not_moved(self):
        old = await self.f3(gateway(None, legacy=self.legacy))
        created = await old.create_addon_restart_plan(addon_slug=SLUG)
        plan = await self.grant(old, created)
        self.assertEqual(
            self.repository.get(plan["plan_id"]).operational.provider,
            LEGACY_PROVIDER,
        )
        new = await self.f3()
        await new.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(
            self.repository.get(plan["plan_id"]).operational.provider,
            LEGACY_PROVIDER,
        )

    async def test_the_other_four_are_refused_before_any_request(self):
        service = await self.f3()
        self.supervisor.requests.clear()
        for action, inputs in {
            "start": {}, "stop": {},
            "update": {"acknowledge_version_relation": ACK},
            "set_addon_options": {
                "changes": [{"path": ["log_level"], "value": "debug"}]},
        }.items():
            for slug in (SLUG, UPSTREAM_SLUG, "self", SELF.slug):
                with self.subTest(action=action, slug=slug):
                    with self.assertRaises(GovernanceError) as raised:
                        await service.create_addon_restart_plan(
                            addon_slug=slug, action=action, **inputs)
                    self.assertEqual(raised.exception.code,
                                     ErrorCode.OPERATIONAL_VALIDATION_FAILED)
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(self.legacy.calls, [])
        self.assertEqual(self.repository.list(), [])


class ExactIdentityTests(_F3Harness):
    """PR829-R1-H1: a shortened or missing identity value is never proof.

    The Supervisor client cuts a long name and drops a version it cannot
    show, so two different add-on states can look the same afterwards.
    """

    # The add-on when it was planned, and when it is read again.
    LOSSY = {
        "two versions of 65 characters": (
            {"version": "1" * 64 + "a"}, {"version": "1" * 64 + "b"}),
        "two names of 201 characters": (
            {"name": "n" * 200 + "a"}, {"name": "n" * 200 + "b"}),
        # A value at the cap cannot be told from a cut one.
        "a name of 200 characters": ({"name": "n" * 200}, {"name": "n" * 200}),
        "no version": ({"version": None}, {"version": None}),
        "no name": ({"name": None}, {"name": None}),
        "a name that is not text": ({"name": 7}, {"name": 8}),
        # The same for a value that is only lost on one side.
        "a name that grew to 200 characters": (
            {"name": "n" * 200}, {"name": "n" * 201}),
    }
    TARGETS = (SLUG, "self")

    def put(self, slug, changes):
        if slug == "self":
            self.supervisor.self_record = self_record() | changes
        else:
            self.supervisor.addons[slug] = info(slug) | changes

    async def plain(self, lifecycle=None):
        return await self.started(lifecycle or self.lifecycle())

    @staticmethod
    def old_code():
        """The check as it was: every shortened value is accepted."""

        return mock.patch.object(
            operational_lifecycle, "_identity_is_complete", return_value=True)

    def bound(self, changes):
        """Engineering's identity as its own resolver would report it."""

        shown = self_record() | changes
        name, version = shown["name"], shown["version"]
        return replace(
            SELF, name=name[:200] if isinstance(name, str) else None,
            version=version if version and len(version) <= 64 else None,
            repository=(shown["repository"] or "")[:200] or None)

    def lossy_lifecycle(self, slug, changes, **options):
        identity = self.bound(changes) if slug == "self" else SELF
        return gateway(self.supervisor, legacy=self.legacy, runtime=RUNTIME,
                       self_identity=identity, **options)

    async def test_no_plan_is_made(self):
        for name, (planned, _) in self.LOSSY.items():
            for slug in self.TARGETS:
                with self.subTest(name, slug=slug):
                    self.put(slug, planned)
                    service = await self.plain(
                        self.lossy_lifecycle(slug, planned))
                    with self.assertRaises(GovernanceError) as raised:
                        await service.create_addon_restart_plan(addon_slug=slug)
                    self.assertEqual(
                        raised.exception.code,
                        ErrorCode.SELF_ADDON_IDENTITY_UNAVAILABLE
                        if slug == "self"
                        else ErrorCode.OPERATIONAL_CONTRACT_MISMATCH)
                    # The answer names no value of the add-on.
                    answer = json.dumps(raised.exception.as_dict()
                                        if hasattr(raised.exception, "as_dict")
                                        else vars(raised.exception), default=str)
                    for value in ("n" * 20, "1" * 20):
                        self.assertNotIn(value, answer + str(raised.exception))
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.repository.list(), [])

    async def test_a_stored_plan_is_refused_before_it_is_sent(self):
        for name, (planned, current) in self.LOSSY.items():
            for slug in self.TARGETS:
                for f3 in (False, True):
                    with self.subTest(name, slug=slug, f3=f3):
                        lifecycle = self.lossy_lifecycle(slug, planned)
                        service = await (self.f3 if f3 else self.plain)(lifecycle)
                        self.put(slug, planned)
                        with self.old_code():
                            created = await service.create_addon_restart_plan(
                                addon_slug=slug)
                        plan = await self.grant(service, created)
                        self.put(slug, current)
                        if f3:
                            result = await service.apply(
                                plan["plan_id"], plan["plan_hash"])
                            self.assertEqual(
                                result["task_state"], "failed_pre_dispatch")
                            self.assertIs(
                                result["provider_dispatch_occurred"], False)
                        else:
                            with self.assertRaises(GovernanceError):
                                await service.apply(
                                    plan["plan_id"], plan["plan_hash"])
                        self.assertEqual(self.supervisor.posts, [])

    async def read_back(self, slug, planned, current):
        """One restart planned by the old code and read back by this one."""

        self.put(slug, planned)
        target = SELF.slug if slug == "self" else slug
        operation = "restart_self_addon" if slug == "self" else "restart_addon"
        with self.old_code():
            evidence = await self.lossy_lifecycle(
                slug, planned).planning_evidence(operation, target)
        self.put(slug, current)
        after = self.lossy_lifecycle(
            slug, planned, process_instance_id="synthetic-next")
        verify = (after.verify_self_addon_restart if slug == "self"
                  else after.verify_addon_restart)
        return await verify(
            target, baseline=evidence["baseline"],
            provider_response_received=True,
            provider_evidence=evidence["provider"])

    async def test_a_sent_restart_is_not_confirmed(self):
        # Lost on both sides, only when it was planned, only afterwards.
        for name, (planned, current) in self.LOSSY.items():
            for sides in ((planned, current), (planned, {}), ({}, current)):
                for slug in self.TARGETS:
                    with self.subTest(name, slug=slug, sides=sides):
                        result = await self.read_back(slug, *sides)
                        self.assertEqual(result, {
                            "status": "pending",
                            "mismatch_fields": ["addon_identity"],
                            "evidence": {
                                "failure_category": "addon_identity_incomplete",
                                "redispatch_performed": False,
                            },
                        })

    async def test_a_complete_identity_still_settles_the_restart(self):
        longest = {"version": "1" * 64, "name": "n" * 199}
        for slug in self.TARGETS:
            for same in ({}, longest):
                with self.subTest(slug=slug, same=list(same)):
                    result = await self.read_back(slug, same, same)
                    self.assertEqual(result["status"], "verified", result)
                    self.assertIs(result["evidence"]["version_unchanged"], True)
            for changes in ({"version": "1.0.1"}, {"name": "Synthetic other"},
                            {"name": "n" * 199}):
                with self.subTest(slug=slug, changes=changes):
                    result = await self.read_back(slug, {}, changes)
                    self.assertEqual(result["status"], "failed", result)
                    self.assertEqual(
                        result["mismatch_fields"], ["addon_identity"])

    async def test_the_ha_mcp_route_of_an_old_plan_is_unchanged(self):
        # Its provider reports what it always did; equal values still settle.
        class Lossy(type(self.legacy)):
            changes: dict = {}

            async def get_addon(self, slug):
                return await super().get_addon(slug) | self.changes

        legacy = Lossy()
        lifecycle = gateway(self.supervisor, legacy=legacy, runtime=RUNTIME)
        for name, (planned, current) in {
            "no version": ({"version": None}, {"version": None}),
            "no name": ({"name": None}, {"name": None}),
            "a name of 200 characters": ({"name": "n" * 200}, {"name": "n" * 200}),
            "a version that is gone": ({}, {"version": None}),
        }.items():
            with self.subTest(name):
                legacy.changes = planned
                evidence = await lifecycle.planning_evidence(
                    "restart_addon", SLUG, provider=LEGACY_PROVIDER)
                self.assertEqual(
                    evidence["provider"]["provider"], LEGACY_PROVIDER)
                legacy.changes = current
                result = await lifecycle.verify_addon_restart(
                    SLUG, baseline=evidence["baseline"],
                    provider_response_received=True,
                    provider_evidence=evidence["provider"])
                self.assertEqual(
                    result["status"],
                    "verified" if planned == current else "failed", result)
        self.assertEqual(self.supervisor.requests, [])

    async def test_an_acknowledged_restart_stays_open_through_the_service(self):
        # The add-on was ordinary when it was sent; the read-back is not.
        for name, (_, current) in self.LOSSY.items():
            for f3 in (False, True):
                with self.subTest(name, f3=f3):
                    self.put(SLUG, {})
                    self.supervisor.requests.clear()
                    service = await (self.f3 if f3 else self.plain)()
                    created = await service.create_addon_restart_plan(
                        addon_slug=SLUG)
                    plan = await self.grant(service, created)
                    send = type(self.supervisor).__call__

                    async def answer(supervisor, request):
                        reply = await send(supervisor, request)
                        if request.method == "POST":
                            self.put(SLUG, current)
                        return reply

                    with mock.patch.object(
                        type(self.supervisor), "__call__", answer
                    ):
                        result = await service.apply(
                            plan["plan_id"], plan["plan_hash"])
                    if f3:
                        self.assertEqual(result["task_state"], "observing", result)
                        for _ in range(3):  # reading again sends nothing
                            self.clock.advance(minutes=20)
                            await service.f3_runtime.recover_once("periodic")
                        task = service.task_repository.get(result["task_id"])
                        self.assertEqual(
                            task.state.value, "manual_review_required")
                    else:
                        stored = self.repository.get(plan["plan_id"])
                        self.assertEqual(
                            stored.operational.verification.status, "pending")
                    self.assertEqual(
                        self.supervisor.posts, [("/addons/{}/restart", (SLUG,))])
                    # The next one starts from an empty store.
                    await self.asyncTearDown()
                    await self.asyncSetUp()

    async def test_the_longest_exact_values_still_restart(self):
        longest = {"version": "1" * 64, "name": "n" * 199}
        for f3 in (False, True):
            with self.subTest(f3=f3):
                self.put(SLUG, longest)
                self.supervisor.requests.clear()
                service = await (self.f3 if f3 else self.plain)()
                created = await service.create_addon_restart_plan(addon_slug=SLUG)
                plan = await self.grant(service, created)
                await service.apply(plan["plan_id"], plan["plan_hash"])
                stored = self.repository.get(plan["plan_id"])
                self.assertEqual(stored.status.value, "applied")
                self.assertEqual(
                    self.supervisor.posts, [("/addons/{}/restart", (SLUG,))])

    async def test_a_changed_ordinary_addon_is_stale(self):
        for changes in ({"version": "1.0.1"}, {"name": "Synthetic other"},
                        {"repository": "synthetic"}):
            for slug in self.TARGETS:
                for f3 in (False, True):
                    with self.subTest(changes=changes, slug=slug, f3=f3):
                        self.put(slug, {})
                        service = await (self.f3 if f3 else self.plain)()
                        created = await service.create_addon_restart_plan(
                            addon_slug=slug)
                        plan = await self.grant(service, created)
                        self.put(slug, changes)
                        if f3:
                            result = await service.apply(
                                plan["plan_id"], plan["plan_hash"])
                            self.assertEqual(
                                result["task_state"], "failed_pre_dispatch")
                        else:
                            with self.assertRaises(GovernanceError):
                                await service.apply(
                                    plan["plan_id"], plan["plan_hash"])
        self.assertEqual(self.supervisor.posts, [])


class WiringTests(unittest.TestCase):
    """The configured ha-mcp address has no say in the route."""

    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)
        preserve_create_application_state(cls)

    def test_every_address_gives_the_native_client(self):
        class Source:
            async def capture_core_snapshot(self):
                return core_snapshot(
                    "2026.8.1", evidence=core_capability_evidence())

        for name, address in ADDRESSES.items():
            with self.subTest(address=name), tempfile.TemporaryDirectory() as root:
                create_application(
                    replace(app_settings(str(Path(root) / "audit.jsonl")),
                            upstream_dashboard_mcp_url=address),
                    core_snapshot_source=Source(),
                )
                lifecycle = GOVERNANCE.require().lifecycle_gateway
                self.assertIsInstance(lifecycle.addons, sa.SupervisorAddonClient)
                self.assertTrue(lifecycle._addon_restart_is_native(None))


class PlanToolTests(_F3Harness):
    """The served tool behind the gateway, down to the persisted audit row."""

    async def post(self, arguments):
        service = await self.f3()
        self.supervisor.requests.clear()
        tool = get_registered_server()._tool_manager.get_tool(NAME)

        async def app(_scope, receive, send):
            rpc = json.loads((await receive())["body"])
            try:
                rendered, failed = await tool.run(rpc["params"]["arguments"]), False
            except ToolError as error:  # as the server answers a bad value
                rendered, failed = str(error), True
            body = {"jsonrpc": "2.0", "id": rpc["id"], "result": {
                "content": [{"type": "text", "text": rendered}],
                "isError": failed}}
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body",
                        "body": json.dumps(body).encode()})

        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "a.jsonl"
        config = gateway_settings(audit_path=str(path))
        front = AuthenticatedMcpGateway(
            app, config, AuditLogger(str(path), config.access_secret),
            core_runtime=no_core_lease(),
        )
        with mock.patch.object(
            governance_tools.GOVERNANCE, "require", return_value=service
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=front),
                base_url=f"http://127.0.0.1:{config.port}",
            ) as http:
                response = await http.post(
                    f"/{config.access_secret}/mcp",
                    json={"jsonrpc": "2.0", "id": "synthetic-request",
                          "method": "tools/call",
                          "params": {"name": NAME, "arguments": arguments}},
                )
        text = path.read_text(encoding="utf-8")
        (row,) = [item for item in map(json.loads, text.splitlines())
                  if item.get("tool_name") == NAME]
        # A refusal of the gateway itself comes as an event stream.
        (body,) = [line.removeprefix("data: ") for line in response.text.splitlines()
                   if line.startswith(("data: ", "{"))]
        reply = json.loads(body)["result"]["content"][0]["text"]
        return reply, row, text + response.text

    async def test_a_plan_needs_no_core_and_its_row_names_it(self):
        reply, row, _ = await self.post(
            {"addon_slug": SLUG, "expiration_minutes": 30})
        reply = json.loads(reply)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(row["resource_ids"], {"addon_slug": SLUG})
        self.assertEqual(row["parameters"], {
            "action": "restart", "expiration_minutes": 30,
            "acknowledged": False,
            "plan_id": reply["data"]["plan"]["plan_id"],
        })

    async def test_the_reply_names_the_operation_of_the_plan(self):
        for slug, operation in (
            (SLUG, "restart_addon"),
            ("self", "restart_self_addon"),
            (SELF.slug, "restart_self_addon"),
        ):
            with self.subTest(slug=slug):
                reply = json.loads((await self.post({"addon_slug": slug}))[0])
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"]["plan"]["operation"], operation)
                self.assertEqual(reply["metadata"]["operation"], operation)
                self.assertEqual(reply["metadata"]["resource_type"], "addon")
        # No plan, so there is only the operation that was asked for.
        self.supervisor.addons.clear()
        reply = json.loads((await self.post({"addon_slug": SLUG}))[0])
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["metadata"]["operation"], "restart_addon")

    async def test_an_argument_that_is_not_offered_is_refused(self):
        # ``action: stop`` used to be dropped, and a restart was planned.
        change = {"path": [NEEDLE], "value": NEEDLE}
        for extra, expected in (
            ({"action": "stop"}, {"action": "stop"}),
            ({"action": NEEDLE}, {"action": "invalid"}),
            ({"action": [NEEDLE]}, {"action": "invalid"}),
            ({"acknowledge_version_relation": {NEEDLE: NEEDLE}},
             {"acknowledged": True}),
            ({"changes": [change] * 2}, {"change_count": 2}),
            ({"changes": [change] * 33}, {"change_count": 33}),
            ({"changes": [change] * 40}, {"change_count": 33}),
            ({"changes": NEEDLE}, {}),
            ({f"{NEEDLE}_id": NEEDLE}, {}),
        ):
            with self.subTest(extra=list(extra), expected=expected):
                reply, row, text = await self.post({"addon_slug": SLUG, **extra})
                reply = json.loads(reply)
                self.assertIs(reply["success"], False)
                self.assertEqual(reply["error_code"], "invalid_request")
                self.assertEqual(self.supervisor.requests, [])
                self.assertEqual(self.repository.list(), [])
                self.assertNotIn(NEEDLE, text)
                self.assertEqual(row["parameters"], {
                    "action": "restart", "acknowledged": False,
                    "unknown_fields_present": True, **expected,
                })

    async def test_a_value_out_of_range_is_not_in_the_row(self):
        for minutes in (4, 1441, True, "30", 30.0, NEEDLE):
            with self.subTest(minutes=minutes):
                _, row, _ = await self.post(
                    {"addon_slug": SLUG, "expiration_minutes": minutes})
                self.assertNotIn("expiration_minutes", row["parameters"])
                self.assertNotIn(NEEDLE, json.dumps(row))
        for minutes in (5, 1440):
            with self.subTest(minutes=minutes):
                _, row, _ = await self.post(
                    {"addon_slug": SLUG, "expiration_minutes": minutes})
                self.assertEqual(row["parameters"]["expiration_minutes"], minutes)


class ServerCallPathTests(_F3Harness):
    """The refusal as a client meets it: through the server's own call path."""

    async def call(self, service, arguments):
        with mock.patch.object(
            governance_tools.GOVERNANCE, "require", return_value=service
        ):
            result = await get_registered_server().call_tool(NAME, arguments)
        rendered = str(result)
        # The server returns the content alone, or with its structured form.
        content = result[0] if isinstance(result, tuple) else result
        return json.loads(content[0].text), rendered

    async def test_an_argument_that_is_not_offered_does_nothing(self):
        service = await self.f3()
        self.supervisor.requests.clear()
        with mock.patch.object(
            service, "create_addon_restart_plan",
            wraps=service.create_addon_restart_plan,
        ) as planner:
            for extra in ({"action": "stop"}, {"action": "restart"},
                          {NEEDLE: NEEDLE}, {"changes": [NEEDLE]}):
                with self.subTest(extra=extra):
                    reply, rendered = await self.call(
                        service, {"addon_slug": SLUG, **extra})
                    self.assertIs(reply["success"], False)
                    self.assertEqual(reply["error_code"], "invalid_request")
                    self.assertNotIn(NEEDLE, rendered)
                    self.assertNotIn("stop", rendered)
            planner.assert_not_called()
            self.assertEqual(self.supervisor.requests, [])
            self.assertEqual(self.legacy.calls, [])
            self.assertEqual(self.repository.list(), [])
            self.assertEqual(service.task_repository.list(), [])
            reply, _ = await self.call(service, {"addon_slug": SLUG})
            self.assertTrue(reply["success"], reply)
            planner.assert_called_once()

    async def test_the_descriptor_gains_only_the_closed_schema(self):
        from mcp.server.fastmcp.tools import Tool

        function = governance_tools.create_addon_restart_plan
        plain = Tool.from_function(function)
        tools = await get_registered_server().list_tools()
        (served,) = [tool for tool in tools if tool.name == NAME]
        self.assertEqual(served.description, plain.description)
        self.assertEqual(served.inputSchema,
                         {**plain.parameters, "additionalProperties": False})
        self.assertNotIn("additionalProperties", plain.parameters)
        self.assertEqual(
            served.annotations.model_dump(exclude_none=True),
            {"readOnlyHint": False, "destructiveHint": False,
             "idempotentHint": False, "openWorldHint": False})
        names = [tool.name for tool in tools]
        self.assertEqual(len(names), 116)
        self.assertEqual(
            names[names.index(NAME) - 1:names.index(NAME) + 2],
            ["create_scene_configuration_plan", NAME,
             "create_home_assistant_restart_plan"])


class _HeldHarness(_F3Harness):
    async def held(self, slug=SLUG, lifecycle=None):
        """A verified restart whose lock and plan are left behind."""

        service = await self.f3(lifecycle)
        runtime = service.f3_runtime
        created = await service.create_addon_restart_plan(addon_slug=slug)
        plan = await self.grant(service, created)
        with mock.patch.object(
            runtime.locks, "release", side_effect=lambda *_a, **_k: None
        ):
            result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "succeeded_verified", result)
        (declaration,) = runtime.children.declarations_for_task(result["task_id"])
        (path,) = (Path(self.temp.name) / "plans").rglob(f"{plan['plan_id']}.json")
        path.unlink()
        for _ in range(3):
            self.clock.advance(hours=25)
            await runtime.recover_once("periodic")
        rows = [row for row in runtime.locks.records()
                if row.task_id == declaration["child_id"]]
        self.assertTrue(rows and all(row.conflict_hold for row in rows), rows)
        return runtime, declaration


class NativeHoldCountTests(_HeldHarness):
    """A2.8: the holds that an older version could not release."""

    async def inventory(self, runtime):
        return (await runtime.async_health())["downgrade_inventory"]

    async def counted(self, runtime, **changes):
        """The inventory with the declaration's fields replaced on read."""

        children = runtime.children
        collect = children.collect_health

        async def changed(fence):
            data = await collect(fence)
            for envelope in data["envelopes"].values():
                envelope["declaration"] = {**envelope["declaration"], **changes}
            return data

        with mock.patch.object(children, "collect_health", changed):
            return await self.inventory(runtime)

    async def test_a_native_restart_hold_is_counted_and_drained(self):
        runtime, declaration = await self.held()
        self.assertEqual(declaration["provider_dependency_key"],
                         "home_assistant:core")
        found = await self.inventory(runtime)
        self.assertEqual(found["status"], "drained", found)
        self.assertEqual(found["permanent_holds"], 1)
        self.assertEqual(found["native_addon_holds"], 1)

    async def test_a_verified_self_restart_whose_plan_is_gone_is_counted(self):
        lifecycle = self.lifecycle()
        send = type(self.supervisor).__call__

        async def answer(supervisor, request):
            reply = await send(supervisor, request)
            if request.method == "POST":  # Engineering comes back anew
                lifecycle.process_instance_id = "synthetic-next"
            return reply

        with mock.patch.object(type(self.supervisor), "__call__", answer):
            runtime, declaration = await self.held("self", lifecycle)
        self.assertEqual(declaration["capability_id"],
                         "restart_engineering_addon_self")
        self.assertEqual(self.supervisor.posts, [("/addons/self/restart", ())])
        found = await self.inventory(runtime)
        self.assertEqual(found["permanent_holds"], 1)
        self.assertEqual(found["native_addon_holds"], 1)

    async def test_the_capability_and_the_provider_key_decide(self):
        runtime, _ = await self.held()
        for capability in ADDON_CAPABILITIES:
            for key in ("home_assistant:core", None, "synthetic:unknown"):
                with self.subTest(capability=capability, key=key):
                    found = await self.counted(
                        runtime, capability_id=capability,
                        provider_dependency_key=key)
                    self.assertEqual(found["native_addon_holds"], 1, found)
        with self.subTest("ha-mcp restart"):
            found = await self.counted(
                runtime, provider_dependency_key=f"addon:{UPSTREAM_SLUG}")
            self.assertEqual(found["permanent_holds"], 1)
            self.assertEqual(found["native_addon_holds"], 0)
        with self.subTest("not an add-on operation"):
            found = await self.counted(
                runtime, capability_id="apply_dashboard_configuration")
            self.assertEqual(found["permanent_holds"], 1)
            self.assertEqual(found["native_addon_holds"], 0)

    async def test_every_native_operation_has_a_hold_rule(self):
        self.assertEqual(f3_runtime._NATIVE_ADDON_CAPABILITIES,
                         set(ADDON_CAPABILITIES))
        self.assertLessEqual(f3_runtime._LASTING_HOLD_CAPABILITIES,
                             f3_runtime._NATIVE_ADDON_CAPABILITIES)
        self.assertLessEqual(
            f3_runtime._NATIVE_ADDON_CAPABILITIES
            - f3_runtime._LASTING_HOLD_CAPABILITIES,
            f3_runtime._TIMED_HOLD_CAPABILITIES)

    async def test_nothing_is_counted_without_a_hold(self):
        service = await self.f3()
        found = await self.inventory(service.f3_runtime)
        self.assertEqual(found["native_addon_holds"], 0)
        created = await service.create_addon_restart_plan(addon_slug=SLUG)
        plan = await self.grant(service, created)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "succeeded_verified")
        self.clock.advance(hours=1)
        await service.f3_runtime.recover_once("periodic")
        found = await self.inventory(service.f3_runtime)
        self.assertEqual(found["status"], "drained", found)
        self.assertEqual(found["native_addon_holds"], 0)

    async def test_a_timed_hold_that_waits_is_pending_not_counted(self):
        service = await self.f3()
        runtime = service.f3_runtime
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "observing", result)
        # Never confirmed by a new process: manual review with a timed hold.
        self.clock.advance(hours=1)
        await runtime.recover_once("periodic")
        found = await self.inventory(runtime)
        self.assertEqual(found["pending"]["timed_hold_waiting"], 1, found)
        self.assertEqual(found["status"], "pending")
        self.assertEqual(found["native_addon_holds"], 0)
        self.clock.advance(hours=24)
        for _ in range(3):
            await runtime.recover_once("periodic")
            self.clock.advance(seconds=301)
        found = await self.inventory(runtime)
        self.assertEqual(found["status"], "drained", found)
        self.assertEqual(found["native_addon_holds"], 0)

    async def test_the_compact_health_shows_the_count(self):
        from ha_mcp_engineering.health import HealthRegistry, compact_health

        runtime, _ = await self.held()
        registry = HealthRegistry()
        registry.governance = runtime.service
        full = await registry.async_snapshot(
            {"status": "not_checked"}, deep_storage_audit=False)
        block = compact_health(full)["governance"]["f3"]["downgrade_inventory"]
        self.assertEqual(block["native_addon_holds"], 1)


class MissingPlanHoldTests(_HeldHarness):
    """The plan of a sent restart is gone: its outcome decides the hold."""

    async def sent_and_lost(self, slug, outcome, *, settled=False):
        """A sent restart with this outcome whose plan is then removed.

        ``settled``: manual review and its hold are there before the plan goes.
        """

        lifecycle = self.lifecycle()
        service = await self.f3(lifecycle)
        runtime = service.f3_runtime
        created = await service.create_addon_restart_plan(addon_slug=slug)
        plan = await self.grant(service, created)
        send = type(self.supervisor).__call__
        verified = outcome == "succeeded_verified"

        async def answer(supervisor, request):
            reply = await send(supervisor, request)
            if verified and request.method == "POST":  # Engineering is new
                lifecycle.process_instance_id = "synthetic-next"
            return reply

        if verified:
            # The lock is left behind, as after a crash before its release.
            fault = mock.patch.object(runtime.locks, "release",
                                      side_effect=lambda *_a, **_k: None)
        else:
            fault = mock.patch.object(
                lifecycle, "verify_addon_restart",
                side_effect=LifecycleGatewayError("addon_observation_unavailable"))
        with fault, mock.patch.object(type(self.supervisor), "__call__", answer):
            result = await service.apply(plan["plan_id"], plan["plan_hash"])
            self.assertEqual(
                result["task_state"], outcome if verified else "observing", result)
            (item,) = runtime.children.declarations_for_task(result["task_id"])
            child = item["child_id"]
            if settled:
                await self.at(service, child, 1)
                self.assertEqual(
                    runtime.children.get(child).normalized_outcome, outcome)
        (path,) = (Path(self.temp.name) / "plans").rglob(f"{plan['plan_id']}.json")
        path.unlink()
        return service, child

    async def at(self, service, child, hours):
        """What the periodic passes have left ``hours`` after the send."""

        runtime = service.f3_runtime
        sent = datetime.fromisoformat(
            runtime.children.get(child).dispatch_intent["committed_at"])
        self.clock.advance(
            seconds=(sent + timedelta(hours=hours) - self.clock()).total_seconds())
        for _ in range(3):
            # The order of the add-on's own pass: F3 first, then the tasks.
            await runtime.recover_once("periodic")
            await service.reconcile_execution_tasks(trigger="periodic")
            self.clock.advance(seconds=301)
        found = (await runtime.async_health())["downgrade_inventory"]
        return {
            "outcome": runtime.children.get(child).normalized_outcome,
            "rows": [[row.key, row.conflict_hold]
                     for row in runtime.locks.records() if row.task_id == child],
            "waiting": found["pending"].get("timed_hold_waiting", 0),
            "native": found["native_addon_holds"],
        }

    async def test_only_the_verified_restart_is_held_for_good(self):
        for slug, key in ((SLUG, f"addon:{SLUG}"), ("self", f"addon:{SELF.slug}")):
            for outcome, settled in (
                ("manual_review_required", False),
                ("manual_review_required", True),
                ("succeeded_verified", False),
            ):
                with self.subTest(slug=slug, outcome=outcome, settled=settled):
                    service, child = await self.sent_and_lost(
                        slug, outcome, settled=settled)
                    timed = outcome == "manual_review_required"
                    held = {"outcome": outcome, "rows": [[key, True]],
                            "waiting": int(timed), "native": int(not timed)}
                    self.assertEqual(await self.at(service, child, 23), held)
                    self.assertEqual(
                        await self.at(service, child, 24.1),
                        {**held, "rows": [], "waiting": 0} if timed else held)
                    self.assertEqual(len(self.supervisor.posts), 1)
                # The next case starts from an empty store.
                await self.asyncTearDown()
                await self.asyncSetUp()


def _available(commit) -> bool:
    try:
        return not subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", commit + "^{commit}"],
            capture_output=True,
        ).returncode
    except OSError:
        return False


@unittest.skipUnless(all(map(_available, SHIPPED.values())),
                     "a shipped commit is not in this checkout")
class RollbackTests(_HeldHarness):
    """A2.8: the exact shipped code opens restart records of this version."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.sources = {}
        for name, commit in SHIPPED.items():
            archive = subprocess.run(
                ["git", "-C", str(ROOT), "archive", commit],
                capture_output=True, check=True).stdout
            cls.sources[name] = Path(scratch.name).resolve() / name
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(cls.sources[name], filter="data")

    async def opened_by(self, name, plan, *hours, child=None, apply=False):
        source, now = self.sources[name], self.clock()
        request = {
            "plan_id": plan["plan_id"], "plan_hash": plan["plan_hash"],
            "child_id": child, "apply": apply,
            "times": [(now + timedelta(hours=step)).isoformat()
                      for step in (0, *hours)],
        }
        done = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-P", str(ROOT / "tests/hamcp860_restart_reader.py"),
             str(source), self.temp.name, json.dumps(request)],
            cwd=source, capture_output=True, text=True, timeout=300,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(
                (str(source), str(source / "hass_mcp_engineering_beta")))},
        )
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        (line,) = [i for i in done.stdout.splitlines() if i.startswith("RESULT ")]
        answer = json.loads(line.removeprefix("RESULT "))
        self.assertTrue(answer["ready"], answer)
        self.assertEqual(answer["sends"], [])
        return answer

    async def both(self, plan, *hours, **options):
        names = tuple(self.sources)
        answers = await asyncio.gather(
            *(self.opened_by(name, plan, *hours, **options) for name in names))
        return dict(zip(names, answers))

    async def sent(self, slug):
        """A restart that was sent and is not yet confirmed."""

        service = await self.f3()
        created = await service.create_addon_restart_plan(addon_slug=slug)
        plan = await self.grant(service, created)
        with mock.patch.object(
            service.lifecycle_gateway, "verify_addon_restart",
            side_effect=LifecycleGatewayError("addon_observation_unavailable"),
        ):
            result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "observing", result)
        (item,) = service.f3_runtime.children.declarations_for_task(
            result["task_id"])
        return service.f3_runtime, plan, item["child_id"]

    async def test_a_plan_that_was_not_applied(self):
        for slug, operation in (
            (SLUG, "restart_addon"), ("self", "restart_self_addon")
        ):
            service = await self.f3()
            created = await service.create_addon_restart_plan(addon_slug=slug)
            for name, answer in (await self.both(created["plan"])).items():
                with self.subTest("planned", slug=slug, version=name):
                    self.assertEqual(answer["operation"], operation)
                    self.assertEqual(answer["status"], "awaiting_approval")
            plan = await self.grant(service, created)
            for name, answer in (await self.both(plan, 1, apply=True)).items():
                with self.subTest("approved", slug=slug, version=name):
                    self.assertEqual(answer["apply"], "failed_pre_dispatch", answer)
                    self.assertIs(answer["provider_dispatch_occurred"], False)
                    self.assertEqual(answer["rows"], [])

    async def test_a_finished_restart(self):
        service = await self.f3()
        created = await service.create_addon_restart_plan(addon_slug=SLUG)
        plan = await self.grant(service, created)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "succeeded_verified")
        (item,) = service.f3_runtime.children.declarations_for_task(
            result["task_id"])
        for name, answer in (
            await self.both(plan, 1, 25, child=item["child_id"])
        ).items():
            with self.subTest(version=name):
                self.assertEqual(answer["outcome"], "succeeded_verified")
                self.assertEqual(answer["dispatch_count"], 1)
                self.assertEqual(answer["rows"], [])

    async def test_a_restart_that_was_sent(self):
        for slug, key in ((SLUG, f"addon:{SLUG}"), ("self", f"addon:{SELF.slug}")):
            _, plan, child = await self.sent(slug)
            # Past the evidence deadline: held. Only beta.25 frees it later.
            early = await self.both(plan, 1, 1.1, child=child)
            late = await self.both(plan, 1, 1.1, 25, 25.1, 25.2, child=child)
            for name in self.sources:
                with self.subTest(slug=slug, version=name):
                    self.assertEqual(early[name]["outcome"],
                                     "manual_review_required")
                    self.assertEqual(early[name]["rows"], [[key, True]])
                    self.assertEqual(late[name]["dispatch_count"], 1)
                    self.assertEqual(
                        late[name]["rows"],
                        [] if name == "beta25" else [[key, True]])
            # The next target starts from an empty store.
            await self.asyncTearDown()
            await self.asyncSetUp()

    async def test_the_timed_hold_of_a_plan_that_is_gone(self):
        for slug, key in ((SLUG, f"addon:{SLUG}"), ("self", f"addon:{SELF.slug}")):
            runtime, plan, child = await self.sent(slug)
            self.clock.advance(hours=1)
            with mock.patch.object(
                runtime.service.lifecycle_gateway, "verify_addon_restart",
                side_effect=LifecycleGatewayError("addon_observation_unavailable"),
            ):
                await runtime.recover_once("periodic")
            self.assertEqual(runtime.children.get(child).normalized_outcome,
                             "manual_review_required")
            (path,) = (Path(self.temp.name) / "plans").rglob(
                f"{plan['plan_id']}.json")
            path.unlink()
            early = await self.both(plan, 0.1, 22, child=child)
            late = await self.both(plan, 0.1, 22, 24, 24.1, child=child)
            for name in self.sources:
                with self.subTest(slug=slug, version=name):
                    self.assertNotIn("status", late[name])  # it has no plan
                    self.assertEqual(late[name]["outcome"],
                                     "manual_review_required")
                    self.assertEqual(late[name]["dispatch_count"], 1)
                    self.assertEqual(early[name]["rows"], [[key, True]])
                    self.assertEqual(
                        late[name]["rows"],
                        [] if name == "beta25" else [[key, True]])
            # The next target starts from an empty store.
            await self.asyncTearDown()
            await self.asyncSetUp()

    async def test_a_sent_restart_whose_parent_has_ended(self):
        runtime, plan, child = await self.sent(SLUG)
        service = runtime.service
        self.clock.advance(hours=1)
        with mock.patch.object(
            service, "_f3_owns_post_dispatch_reconciliation", return_value=False
        ):
            await service.reconcile_execution_tasks(trigger="periodic")
        (task,) = service.task_repository.list()
        self.assertIn(task.state, TERMINAL_TASK_STATES)
        self.assertFalse(runtime.children.get(child).terminal)
        answers = await self.both(plan, 0.1, 0.2, child=child)
        # Only beta.25 settles it; beta.24 leaves it. Neither frees the lock.
        self.assertEqual(answers["beta25"]["outcome"], "manual_review_required")
        self.assertEqual(answers["beta25"]["rows"], [[f"addon:{SLUG}", True]])
        self.assertEqual(answers["beta24"]["outcome"], "observing")
        self.assertIn(f"addon:{SLUG}", dict(answers["beta24"]["rows"]))

    async def test_a_sent_restart_near_the_recovery_bound(self):
        runtime, plan, child = await self.sent(SLUG)
        with mock.patch.object(
            runtime.service.lifecycle_gateway, "verify_addon_restart",
            side_effect=RuntimeError("synthetic read that never returned"),
        ):
            for _ in range(20):
                claims = consecutive_recovery_claims(
                    runtime.children.get(child).events)
                if claims == RECOVERY_CLAIM_BOUND - 1:
                    break
                self.clock.advance(seconds=61)
                await runtime.recover_once("startup")
        self.assertEqual(claims, RECOVERY_CLAIM_BOUND - 1)
        self.assertFalse(runtime.children.get(child).terminal)
        for name, answer in (await self.both(plan, 1, 1.1, child=child)).items():
            with self.subTest(version=name):
                self.assertEqual(answer["outcome"], "manual_review_required")
                self.assertEqual(answer["dispatch_count"], 1)
                self.assertEqual(answer["rows"], [[f"addon:{SLUG}", True]])

    async def test_a_restart_whose_record_was_trimmed(self):
        # This version settles below the size limit, so a full record needs
        # its own event writer; its own recovery then trims and settles it.
        runtime, plan, child = await self.sent(SLUG)
        children = runtime.children
        record = children.get(child)
        while len(record.events) < MAX_EXECUTION_EVENTS:
            append_execution_event(
                record,
                event_type=("recovery_claimed", "execution_claim_yielded")[
                    len(record.events) % 2],
                occurred_at=self.clock().isoformat(),
                diagnostic_codes=("redispatch_prohibited",),
            )
        children._write_unlocked(record)
        for _ in range(4):
            self.clock.advance(seconds=125)
            await runtime.recover_once("startup")
        record = children.get(child)
        self.assertTrue(record.terminal)
        self.assertTrue(any(
            code.startswith(RECOVERY_DROPPED_CODE_PREFIX)
            for event in record.events for code in event["diagnostic_codes"]))
        for name, answer in (await self.both(plan, 1, child=child)).items():
            with self.subTest(version=name):
                self.assertEqual(answer["outcome"], record.normalized_outcome)
                self.assertEqual(answer["dispatch_count"], 1)
                self.assertEqual(answer["rows"], [[f"addon:{SLUG}", True]])

    async def test_the_lasting_hold_of_a_plan_that_is_gone(self):
        runtime, declaration = await self.held()
        plan = {"plan_id": declaration["plan_id"], "plan_hash": "0" * 64}
        for name, answer in (
            await self.both(plan, 1, 25, 49, child=declaration["child_id"])
        ).items():
            with self.subTest(version=name):
                self.assertEqual(answer["outcome"], "succeeded_verified")
                self.assertEqual(answer["rows"], [[f"addon:{SLUG}", True]])


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both.
    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
