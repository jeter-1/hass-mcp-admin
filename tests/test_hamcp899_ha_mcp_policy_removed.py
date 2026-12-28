"""HAMCP-899 (2.21.0 H4): what the end of the ha-mcp policy must not change.

Every test but the last two classes was green on the code before the policy,
its registry and the provider ``standard_ha_mcp`` went, and must stay green
after it:

- an ordinary native add-on restart takes exactly the same locks;
- a name that once was a delegated ha-mcp read is refused with the same codes;
- ``call_service`` and ``reload_domain`` are refused with the same codes;
- a restart plan that v2.4.2-beta.25 stored for the ha-mcp add-on itself is
  refused, and nothing is sent.

``AfterTheRemovalTests`` and ``KnownSecretTests`` hold what is new: the text
and the provider name of a refusal, and the secrets that a read screens for now
that no ha-mcp address is one of them.

All data is synthetic.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.capabilities import (  # noqa: E402
    FORMER_DELEGATED_READ_NAMES,
    capability_for_tool,
)
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.providers.dispatch import (  # noqa: E402
    CanonicalProviderDispatcher,
)
from ha_mcp_engineering.statistics_read import (  # noqa: E402
    native as statistics_native,
)
from ha_mcp_engineering.tools import compatibility  # noqa: E402

# Modules, not their classes, so their own tests are not collected here.
from tests import test_f3_runtime_integration as f3  # noqa: E402
from tests import test_hamcp164_core_gate_fail_closed as gate  # noqa: E402
from tests import test_hamcp809_addon_restart_service as restarts  # noqa: E402
from tests.test_hamcp809_addon_lifecycle import RUNTIME, gateway  # noqa: E402
from tests.test_hamcp898_stored_ha_mcp_plans import NoContact  # noqa: E402

SLUG = "core_vlc"

# The reads of ha-mcp 9.2.0 that this server once passed on, as they were named.
FORMER_READS = frozenset({
    "ha_config_get_automation", "ha_config_get_calendar_events",
    "ha_config_get_category", "ha_config_get_label", "ha_config_get_scene",
    "ha_config_get_script", "ha_config_list_dashboard_resources",
    "ha_config_list_groups", "ha_config_list_helpers", "ha_eval_template",
    "ha_get_automation_traces", "ha_get_blueprint", "ha_get_device",
    "ha_get_entity", "ha_get_entity_exposure", "ha_get_history",
    "ha_get_integration", "ha_get_overview", "ha_get_state",
    "ha_get_system_health", "ha_get_todo", "ha_get_zone",
    "ha_list_floors_areas", "ha_list_services",
    "ha_mcp__ha_config_get_automation", "ha_mcp__ha_config_get_calendar_events",
    "ha_mcp__ha_config_get_category", "ha_mcp__ha_config_get_label",
    "ha_mcp__ha_config_get_scene", "ha_mcp__ha_config_get_script",
    "ha_mcp__ha_config_list_dashboard_resources", "ha_mcp__ha_config_list_groups",
    "ha_mcp__ha_config_list_helpers", "ha_mcp__ha_eval_template",
    "ha_mcp__ha_get_app", "ha_mcp__ha_get_automation_traces",
    "ha_mcp__ha_get_device", "ha_mcp__ha_get_entity",
    "ha_mcp__ha_get_entity_exposure", "ha_mcp__ha_get_history",
    "ha_mcp__ha_get_integration", "ha_mcp__ha_get_overview",
    "ha_mcp__ha_get_skill_guide", "ha_mcp__ha_get_state",
    "ha_mcp__ha_get_system_health", "ha_mcp__ha_get_todo", "ha_mcp__ha_get_zone",
    "ha_mcp__ha_list_floors_areas", "ha_mcp__ha_list_services",
    "ha_mcp__ha_manage_blueprints", "ha_mcp__ha_search",
})
# These three keep their name and are native tools now.
NATIVE_READS = frozenset({"ha_get_app", "ha_get_skill_guide", "ha_search"})

FIXTURE = ROOT / "tests" / "fixtures" / "hamcp899_ha_mcp_addon_plan"
GENERATOR = ROOT / "scripts" / "generate_hamcp899_ha_mcp_addon_plan_fixture.py"
PROVENANCE = json.loads((FIXTURE / "provenance.json").read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class NativeAddonRestartLockTests(restarts._ServiceHarness):
    async def test_an_ordinary_restart_takes_exactly_these_locks(self):
        lifecycle = gateway(self.supervisor, runtime=RUNTIME)
        service = restarts._with_f3(self, self.service(lifecycle), lifecycle)
        await service.f3_runtime.recover_once("startup")
        asked, held = [], []
        acquire = service.f3_runtime.locks.acquire

        async def spy(requests, **kwargs):
            requests = tuple(requests)
            handle = await acquire(requests, **kwargs)
            asked.append([
                (item.key, str(item.mode), tuple(map(str, item.scopes)),
                 tuple(item.reason_codes))
                for item in requests
            ])
            held.append(sorted(
                (row.key, str(row.mode)) for row in service.f3_runtime.locks.records()
            ))
            return handle

        created = await service.create_addon_restart_plan(addon_slug=SLUG)
        plan = await self.grant(service, created)
        with mock.patch.object(service.f3_runtime.locks, "acquire", spy):
            result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertIs(result["provider_dispatch_occurred"], True)
        self.assertEqual(
            [[
                ("addon:core_vlc", "exclusive", ("resource",),
                 ("installed_addon_restart",)),
                ("addon:home-assistant-supervisor", "shared", ("provider",),
                 ("upstream_provider_dependency",)),
                ("home_assistant:core", "shared", ("resource",),
                 ("home_assistant_availability_dependency",)),
            ]],
            asked,
        )
        self.assertEqual(
            [[
                ("addon:core_vlc", "exclusive"),
                ("addon:home-assistant-supervisor", "shared"),
                ("home_assistant:core", "shared"),
            ]],
            held,
        )


class FormerReadTests(unittest.IsolatedAsyncioTestCase):
    def test_the_list_is_what_the_policy_named(self):
        self.assertEqual(51, len(FORMER_READS))
        # Compared with the reviewed policy itself in the commit before it went.
        self.assertEqual(FORMER_READS, FORMER_DELEGATED_READ_NAMES)
        for name in NATIVE_READS:
            self.assertTrue(capability_for_tool(name), name)
        for name in FORMER_READS:
            self.assertFalse(capability_for_tool(name), name)

    async def test_every_former_read_is_refused_before_any_send(self):
        for name in sorted(FORMER_READS):
            with self.subTest(tool=name):
                core = gate.RecordingCore()
                front, app = gate.gateway_for(core)
                body = await gate.call(front, name)
                self.assertIs(gate.tool_result(body)["isError"], True)
                payload = gate.failure_payload(body)
                self.assertEqual("UpstreamNotAdmitted", payload["error"])
                self.assertEqual("provider_unavailable", payload["error_code"])
                self.assertIs(payload["retryable"], False)
                details = payload["details"]
                self.assertEqual("upstream_not_admitted", details["reason"])
                self.assertIs(details["provider_dispatch_occurred"], False)
                self.assertIs(details["core_authority_acquired"], False)
                self.assertEqual(0, details["home_assistant_request_count"])
                self.assertEqual(0, details["upstream_request_count"])
                self.assertEqual([], app.calls)
                self.assertEqual([], core.acquired)


class ExecutionToolRefusalTests(unittest.IsolatedAsyncioTestCase):
    """Only the name of the provider that does not exist may change."""

    async def test_the_two_tools_are_refused_with_the_same_codes(self):
        called = []

        async def action():
            called.append(True)

        dispatcher = CanonicalProviderDispatcher()
        for tool in ("call_service", "reload_domain"):
            for reply in (
                await dispatcher.execute(
                    tool, action, arguments={}, response_limit=20_000),
                await dispatcher.enforce_prevalidation(tool, response_limit=20_000),
            ):
                with self.subTest(tool=tool):
                    payload = json.loads(reply)
                    self.assertIs(payload["success"], False)
                    self.assertEqual("GovernanceError", payload["error"])
                    self.assertEqual("provider_unavailable", payload["error_code"])
                    self.assertEqual(
                        "The required capability provider is unavailable.",
                        payload["message"],
                    )
                    self.assertEqual({}, payload["details"])
                    self.assertIs(payload["retryable"], False)
                    self.assertEqual(1, len(payload["warnings"]))
                    route = payload["metadata"]["routing"]
                    self.assertEqual("deprecated", route["lifecycle_status"])
                    self.assertIs(route["fallback_occurred"], False)
                    self.assertIsNone(route["direct_access_policy"])
                    (source,) = payload["metadata"]["source_coverage"]
                    self.assertEqual(
                        ("ordinary_service_execution", "unavailable", 0,
                         "provider_unavailable", False, False),
                        (source["provider_capability"], source["completeness"],
                         source["evidence_count"], source["failure_category"],
                         source["upstream_attempted"], source["fallback_occurred"]),
                    )
                    self.assertEqual(route["provider"], source["provider"])
                    self.assertEqual(
                        0, payload["timing"]["home_assistant_request_count"])
                    self.assertEqual(0, payload["timing"]["upstream_request_count"])
        self.assertEqual([], called)

    async def test_the_two_functions_refuse_on_their_own(self):
        # The registered function behind the dispatcher, called without it.
        for function, arguments in (
            (compatibility.call_service, ("synthetic", "synthetic")),
            (compatibility.reload_domain, ("synthetic",)),
        ):
            inner = getattr(function, "__wrapped__", function)
            with self.subTest(tool=function.__name__):
                with self.assertRaises(GovernanceError) as caught:
                    await inner(*arguments)
                self.assertEqual(
                    ErrorCode.PROVIDER_UNAVAILABLE, caught.exception.code)
                self.assertEqual(
                    {"provider", "fallback"}, set(caught.exception.details))
                self.assertEqual("none", caught.exception.details["fallback"])


class StoredAddonPlanTests(unittest.IsolatedAsyncioTestCase):
    """The restart plan of the ha-mcp add-on, written by v2.4.2-beta.25."""

    def test_the_fixture_is_what_the_shipped_writer_wrote(self):
        self.assertEqual("v2.4.2-beta.25", PROVENANCE["source"]["tag"])
        self.assertEqual(
            "5cbc80f9f23b69f0ef5c030bad16e6878cf4088c", PROVENANCE["source"]["commit"]
        )
        self.assertEqual(_sha256(GENERATOR), PROVENANCE["generator_sha256"])
        self.assertEqual(
            PROVENANCE["files"],
            {
                path.relative_to(FIXTURE).as_posix(): _sha256(path)
                for path in FIXTURE.rglob("*")
                if path.is_file() and path.name != "provenance.json"
            },
        )

    async def stored(self):
        """The current service over a verbatim copy of the shipped store."""

        case = f3.F3OperationalActivationTests()
        await case.asyncSetUp()
        self.addAsyncCleanup(case.asyncTearDown)
        plans = Path(case.temp.name) / "plans"
        shutil.rmtree(plans)
        shutil.copytree(FIXTURE / "plans", plans)
        case.clock.value = datetime.fromisoformat(PROVENANCE["record"]["clock"])
        contacts = NoContact()
        service = f3.ChangeGovernanceService(
            f3.ChangePlanRepository(plans),
            f3.LegacyGateway(),
            f3.AuditLogger(str(plans.parent / "stored-audit.jsonl"), "synthetic"),
            now=case.clock,
            operational_gateway=contacts,
            lifecycle_gateway=contacts,
        )
        service.f3_runtime = f3.F3RuntimeIntegration(
            service=service,
            storage_root=str(plans),
            configuration_gateway=f3._UnusedExactConfigurationGateway(),
            backup_gateway=contacts,
            lifecycle_gateway=contacts,
            retention_days=90,
        )
        await service.f3_runtime.recover_once("startup")
        return service, plans, contacts

    async def test_the_stored_plan_is_refused_and_nothing_is_sent(self):
        service, plans, contacts = await self.stored()
        record = PROVENANCE["record"]

        def files():
            return {
                path.relative_to(plans).as_posix(): _sha256(path)
                for path in plans.rglob("*") if path.is_file()
            }

        before = files()
        self.assertEqual(
            record["plan_hash"], service.get_plan(record["plan_id"])["plan_hash"])
        with self.assertRaises(GovernanceError) as caught:
            await service.apply(record["plan_id"], record["plan_hash"])
        self.assertEqual(
            ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE, caught.exception.code)
        self.assertEqual(
            "operational_plan_predates_native_provider",
            caught.exception.details["reason"],
        )
        self.assertEqual(before, files())
        self.assertEqual((), service.f3_runtime.locks.records())
        self.assertEqual([], contacts.calls)

    async def test_no_fresh_state_of_this_version_matches_the_stored_plan(self):
        service, _plans, contacts = await self.stored()
        plan = service.repository.get(PROVENANCE["record"]["plan_id"])
        operational = plan.operational
        self.assertEqual("upstream_ha_mcp_addon", operational.baseline["target_class"])
        self.assertEqual("9.2.0", operational.baseline["runtime"]["upstream_version"])
        fresh = deepcopy(operational.baseline)
        # The runtime state of this version: ha-mcp is never admitted.
        fresh["runtime"].update(
            upstream_version=None, upstream_protocol=None,
            upstream_catalog_fingerprint=None, upstream_admission_status=None,
        )
        self.assertIs(
            service._lifecycle_preflight_matches(
                plan, operational.provider_capability_evidence, fresh),
            False,
        )
        self.assertEqual([], contacts.calls)


class AfterTheRemovalTests(unittest.IsolatedAsyncioTestCase):
    """What a caller reads now that no provider is left."""

    async def test_the_two_tools_name_no_provider(self):
        async def action():
            raise AssertionError("the tool ran")

        dispatcher = CanonicalProviderDispatcher()
        for tool in ("call_service", "reload_domain"):
            for reply in (
                await dispatcher.execute(
                    tool, action, arguments={}, response_limit=20_000),
                await dispatcher.enforce_prevalidation(tool, response_limit=20_000),
            ):
                with self.subTest(tool=tool):
                    payload = json.loads(reply)
                    route = payload["metadata"]["routing"]
                    self.assertEqual(
                        ("unavailable", "none"),
                        (route["classification"], route["provider"]),
                    )

    async def test_the_two_functions_name_no_provider(self):
        for function, arguments in (
            (compatibility.call_service, ("synthetic", "synthetic")),
            (compatibility.reload_domain, ("synthetic",)),
        ):
            inner = getattr(function, "__wrapped__", function)
            with self.subTest(tool=function.__name__):
                with self.assertRaises(GovernanceError) as caught:
                    await inner(*arguments)
                self.assertEqual(
                    {"provider": "none", "fallback": "none"},
                    caught.exception.details,
                )

    async def test_a_former_read_says_where_to_look(self):
        front, app = gate.gateway_for(gate.RecordingCore())
        payload = gate.failure_payload(await gate.call(front, "ha_get_state"))
        self.assertEqual(
            "This read came from ha-mcp, which this server no longer uses. "
            "Use a native tool; list_capabilities names them.",
            payload["message"],
        )
        self.assertEqual([], app.calls)


class KnownSecretTests(unittest.TestCase):
    """Both credentials are screened for; an empty one never is."""

    def test_statistics_and_state_runs(self):
        for access, token, expected in (
            ("synthetic-access", "synthetic-token", ("synthetic-access", "synthetic-token")),
            ("", "synthetic-token", ("synthetic-token",)),
            ("synthetic-access", "", ("synthetic-access",)),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(expected, statistics_native.known_secrets_for(
                    SimpleNamespace(access_secret=access, ha_token=token)))

    def test_a_template_reply(self):
        with mock.patch.object(compatibility, "ACCESS_SECRET", "synthetic-access"), \
                mock.patch.object(compatibility, "HA_TOKEN", "synthetic-token"):
            self.assertEqual(
                (("access_secret", ("synthetic-access",)),
                 ("ha_token", ("synthetic-token",))),
                compatibility._template_secret_classes(),
            )


if __name__ == "__main__":
    unittest.main()
