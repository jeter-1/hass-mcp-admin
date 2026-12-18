"""HAMCP-695: a config-entry reload's ``config_entries/get_single`` is leased.

``create_config_entry_reload_plan`` reads one exact entry
(governance/operational_lifecycle.py ``read_config_entry``) at planning, at the
F3 apply preflight and at read-back.  Its static row and its F3 lease named
only core.configuration_validation, core.state_service_discovery,
core.f3_mutation_verification and core.governed_configuration_operation, and
none of them declares that read.  The row now names core.config_entry_read,
and ``f3_requirements`` adds it for a controlled reload whose target is an
exact config entry id.  A reviewed domain reload is unchanged.

Every sender of ``config_entries/get_single`` is swept: each one sits under a
lease whose profile declares ``websocket_config_entries_get_single``.

Only F3 acquires that lease, so an approved config-entry reload refuses
outside F3 before any plan event, task, provider dispatch or Home Assistant
request (L-E3 C).  A domain reload outside F3 is unchanged.  With F3, an
unapproved reload of either kind still stops at F3's own approval check.

The profile is runtime-only and auto-eligible (L-E2 F): a fresh signed
registry admits it on the HAMCP-156 capability checks.  Without current
registry authority it is not admitted, and the plan row and the F3 lease
refuse with the closed reason the row already gives, with no fallback.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3.contracts import OperationTarget  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.profiles import (  # noqa: E402
    CORE_RUNTIME_CAPABILITY_PROFILES,
)
from ha_mcp_engineering.ha_core_readmission.source import (  # noqa: E402
    capability_evidence_for_probes,
)
from ha_mcp_engineering.ha_core_readmission.registry import (  # noqa: E402
    CAPABILITY_CHECK_EXCLUSIONS,
)
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    UNSIGNED_PROFILE_REQUIREMENTS,
    F3RuntimeIntegration,
)
from ha_mcp_engineering.governance import (  # noqa: E402
    created_object_delete as created_object_delete_contract,
    scene_configuration as scene_configuration_contract,
)
from ha_mcp_engineering.governance.models import ChangeOperation  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    CORE_LEASE_REQUIREMENTS_UNAVAILABLE,
    F3_ENTRY_ADMISSION_PROFILES,
    STATIC_TOOL_CORE_REQUIREMENTS,
    f3_entry_admission_profiles,
    f3_requirements,
    static_tool_requirements,
)
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
# Imported as a module so unittest does not collect its test classes here.
import tests.test_2_1a_beta2_operational_lifecycle as lifecycle21a  # noqa: E402
import tests.test_core_capability_admission as admission  # noqa: E402
import tests.test_f3_runtime_integration as f3_integration  # noqa: E402
import tests.test_ha_core_2026_9_integration as core9  # noqa: E402
from tests.test_readonly_upstream_gateway import settings  # noqa: E402


PROFILE = "core.config_entry_read"
GET_SINGLE_CHECK = "websocket_config_entries_get_single"
TOOL = "create_config_entry_reload_plan"
RELOAD = ("reload_home_assistant_configuration_domain", "controlled_reload")
ENTRY_ID = "01SYNTHETICENTRY0000000000"
ENGINEERING = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
SEND = re.compile(r"""["']type["']\s*:\s*["']config_entries/get_single["']""")

# Every module that sends get_single, and the lease that covers its send.
SENDERS = {
    # HAMCP-695: the reload plan row and the F3 lease of a config-entry reload.
    "governance/operational_lifecycle.py": (
        PROFILE,
        (
            lambda: static_tool_requirements(TOOL, {}),
            lambda: f3_requirements(prepared(ENTRY_ID)),
        ),
    ),
    # HAMCP-226: the helper options plan row.
    "governance/helper_options.py": (
        "core.config_entry_helper_options_operation",
        (lambda: static_tool_requirements("create_helper_options_plan", {}),),
    ),
    # HAMCP-069B: only an "enable" reads the entry, under the availability
    # profile the row is narrowed to for that operation.
    "governance/entity_availability_exposure.py": (
        "core.entity_registry_availability_operation",
        (
            lambda: static_tool_requirements(
                "create_entity_availability_exposure_plan", {"operation": "enable"}
            ),
        ),
    ),
}


def prepared(target_id):
    return SimpleNamespace(
        capability_id=RELOAD[0],
        operation=RELOAD[1],
        target=OperationTarget("reload_domain", target_id),
    )


def checks(profile_id):
    return next(
        (
            profile.required_checks
            for profile in CORE_RUNTIME_CAPABILITY_PROFILES
            if profile.capability_id == profile_id
        ),
        (),
    )


class PlanRowTests(unittest.TestCase):
    def test_the_plan_row_names_the_entry_read(self):
        expected = (
            PROFILE,
            "core.configuration_validation",
            "core.state_service_discovery",
        )
        self.assertEqual(tuple(sorted(STATIC_TOOL_CORE_REQUIREMENTS[TOOL])), expected)
        self.assertEqual(tuple(sorted(static_tool_requirements(TOOL, {}))), expected)

    def test_the_domain_reload_plan_row_is_unchanged(self):
        self.assertNotIn(PROFILE, static_tool_requirements("create_reload_plan", {}))

    def test_the_profile_constant_is_exported(self):
        # PR777-R1-04: exported like its sibling profile constants.
        self.assertEqual(routes.CONFIG_ENTRY_READ_PROFILE, PROFILE)
        self.assertIn("CONFIG_ENTRY_READ_PROFILE", routes.__all__)


class F3LeaseTests(unittest.TestCase):
    BASE = {"core.f3_mutation_verification", "core.governed_configuration_operation"}

    def test_a_config_entry_reload_adds_the_entry_read(self):
        self.assertEqual(set(f3_requirements(prepared(ENTRY_ID))), self.BASE | {PROFILE})

    def test_a_domain_reload_is_unchanged(self):
        for domain in ("automation", "script", "input_boolean"):
            with self.subTest(domain=domain):
                self.assertEqual(set(f3_requirements(prepared(domain))), self.BASE)

    def test_a_reload_without_a_target_is_unchanged(self):
        # f3_entry_admission_profiles and the capability-check pins pass an
        # identity with no target; it never names the entry read.
        bare = SimpleNamespace(capability_id=RELOAD[0], operation=RELOAD[1])
        self.assertEqual(set(f3_requirements(bare)), self.BASE)

    def test_the_entry_admission_set_lists_the_read_but_never_requires_it(self):
        # The set stays "compiled minus shipped"; its identity check carries
        # no target, so the reload's entry read is left to the F3 lease.
        self.assertIn(PROFILE, F3_ENTRY_ADMISSION_PROFILES)
        self.assertNotIn(PROFILE, f3_entry_admission_profiles([RELOAD[0]]))

    def test_another_operation_with_an_entry_shaped_target_is_unchanged(self):
        other = SimpleNamespace(
            capability_id="create_full_home_assistant_backup",
            operation="create_full_backup",
            target=OperationTarget("backup", ENTRY_ID),
        )
        self.assertNotIn(PROFILE, f3_requirements(other))


def every_f3_identity():
    """Every reviewed F3 (capability id, operation) pair in routes."""

    pairs = set()
    for name, value in vars(routes).items():
        if name.startswith("_F3_") and name.endswith("_OPERATIONS"):
            if not hasattr(value, "items"):
                pairs.update(value)
            elif all(isinstance(key, tuple) for key in value):
                pairs.update(value)  # identity -> its profile
            else:
                pairs.update(value.items())  # capability -> operation
    return pairs


class EntryAdmissionIndependenceTests(unittest.TestCase):
    """Architect condition on D101b: with the entry read NOT admitted, F3
    entry admission proceeds for every other operation; the read is required
    only on the exact config-entry controlled_reload, by its own lease."""

    def test_the_identity_inventory_is_complete(self):
        pairs = every_f3_identity()
        self.assertIn(RELOAD, pairs)
        self.assertGreater(len(pairs), 30)
        for capability in routes._F3_OPERATIONAL_ENTRY_OPERATIONS:
            self.assertIn(capability, {capability for capability, _ in pairs})

    def test_no_identity_needs_the_read_at_entry(self):
        capabilities = sorted({capability for capability, _ in every_f3_identity()})
        for capability in capabilities:
            with self.subTest(capability=capability):
                self.assertNotIn(PROFILE, f3_entry_admission_profiles([capability]))
        self.assertNotIn(PROFILE, f3_entry_admission_profiles(capabilities))

    def test_only_the_config_entry_reload_lease_names_the_read(self):
        for capability, operation in sorted(every_f3_identity()):
            for target_id in (ENTRY_ID, "automation", None):
                with self.subTest(identity=(capability, operation), target=target_id):
                    item = SimpleNamespace(
                        capability_id=capability,
                        operation=operation,
                        target=OperationTarget("synthetic_695", target_id),
                    )
                    expected = (capability, operation) == RELOAD and target_id == ENTRY_ID
                    self.assertEqual(PROFILE in f3_requirements(item), expected)

    def test_the_runtime_entry_check_never_asks_for_the_read(self):
        asked = []

        def admits(profile):
            asked.append(profile)
            # Core admits every dormant profile except the entry read.
            return profile != PROFILE

        runtime_self = SimpleNamespace(core_runtime=None, _core_admits_profile=admits)
        capabilities = sorted({capability for capability, _ in every_f3_identity()})
        with mock.patch.object(
            f3_runtime_module, "_configuration_capability", lambda op: op.capability
        ):
            for capability in capabilities:
                with self.subTest(capability=capability):
                    plan = SimpleNamespace(
                        contract_version=2,
                        operation=None,
                        operations=(
                            SimpleNamespace(
                                capability=capability,
                                resource_type="synthetic_695",
                                action="synthetic_695",
                                helper_type=None,
                                proposed_config={},
                            ),
                        ),
                    )
                    # Proceeds: no refusal for any F3 identity.
                    F3RuntimeIntegration._refuse_unadmitted_entry(runtime_self, plan)
        self.assertTrue(asked)
        self.assertNotIn(PROFILE, asked)

    def test_every_operational_entry_proceeds_without_the_read(self):
        # PR777-R1-03 (c): a non-v2 plan is checked through
        # ``_unsigned_profiles`` and ``core_runtime``, keyed by the plan's
        # operation and each child's resource type.  Core admits every
        # profile except the entry read, so every entry must proceed.
        queried = []

        def route_status(profiles, **_):
            queried.append(tuple(profiles))
            return {"available": PROFILE not in profiles}

        runtime_self = SimpleNamespace(
            core_runtime=SimpleNamespace(route_status=route_status),
            _core_admits_profile=lambda profile: profile != PROFILE,
        )
        children = [
            SimpleNamespace(
                resource_type=resource_type,
                action=action,
                proposed_config=proposed_config,
            )
            for resource_type in sorted(UNSIGNED_PROFILE_REQUIREMENTS)
            for action, proposed_config in (
                ("update", {}),
                (scene_configuration_contract.ACTION, {}),
                (scene_configuration_contract.CREATE_ACTION, {}),
                (created_object_delete_contract.ACTION, {}),
            )
        ]
        for operation in ChangeOperation:
            for child in (None, *children):
                with self.subTest(operation=operation.value, child=child):
                    plan = SimpleNamespace(
                        contract_version=3,
                        operation=operation,
                        target_id=ENTRY_ID,
                        operations=() if child is None else (child,),
                    )
                    F3RuntimeIntegration._refuse_unadmitted_entry(runtime_self, plan)
        self.assertTrue(queried)
        self.assertFalse(any(PROFILE in profiles for profiles in queried))


class EvidenceTests(unittest.TestCase):
    """The capability check passes on WebSocket transport readiness only."""

    def evidence(self, websocket_version):
        inputs = admission.probe_inputs(None, None, "2026.9.1")
        inputs["websocket_config"] = {"version": websocket_version}
        return {
            item["capability_id"]: item
            for item in capability_evidence_for_probes(**inputs)
        }

    def test_a_ready_websocket_passes_the_get_single_check(self):
        item = self.evidence("2026.9.1")[PROFILE]
        self.assertEqual(item["passed_checks"], [GET_SINGLE_CHECK])
        self.assertIsNotNone(item["semantic_fingerprint"])

    def test_a_websocket_on_another_version_passes_nothing(self):
        self.assertNotIn(PROFILE, self.evidence("2026.9.0"))


class RegistryAuthorityTests(admission.AdmissionBase):
    """L-E2 F: admitted on capability checks only while registry authority is current."""

    def test_the_entry_read_is_auto_eligible_and_not_excluded(self):
        profile = next(
            item for item in CORE_RUNTIME_CAPABILITY_PROFILES if item.capability_id == PROFILE
        )
        self.assertTrue(profile.auto_eligible)
        self.assertNotIn(PROFILE, CAPABILITY_CHECK_EXCLUSIONS)

    async def test_a_fresh_registry_admits_the_entry_read_on_capability_checks(self):
        await self.publish()
        await self.reconcile()
        self.assertIn(PROFILE, self.admitted())
        self.assertEqual(self.reasons({PROFILE}), {PROFILE: admission.CHECKS})
        self.assertTrue(self.core.route_status(static_tool_requirements(TOOL, {}))["available"])
        decision = self.core.acquire_f3_decision(prepared(ENTRY_ID))
        self.assertTrue(decision.requirements_admitted)
        self.assertIsNotNone(decision.authority)

    async def test_a_fresh_registry_lets_the_tool_reach_the_provider(self):
        # PR777-R1-03 (a): the admitted side of PlanRowGatewayTests.
        await self.publish()
        await self.reconcile()
        app = core9._RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=self.core,
        )
        admitted = await core9.Core20269StaticRouteTests._call(
            gateway, TOOL, {"entry_id": ENTRY_ID}
        )
        self.assertNotIn(b"CoreCapabilityUnavailable", admitted)
        self.assertEqual(len(app.calls), 1)

    def assert_closed(self):
        self.assertNotIn(PROFILE, self.admitted())
        row = static_tool_requirements(TOOL, {})
        self.assertIn(PROFILE, row)
        status = self.core.route_status(row)
        self.assertFalse(status["available"])
        # The closed reason the row gave before the entry read joined it.
        self.assertEqual(
            status, self.core.route_status(tuple(c for c in row if c != PROFILE))
        )
        decision = self.core.acquire_f3_decision(prepared(ENTRY_ID))
        self.assertIsNone(decision.authority)
        self.assertFalse(decision.requirements_admitted)
        self.assertEqual(decision.refusal, CORE_LEASE_REQUIREMENTS_UNAVAILABLE)

    async def test_a_registry_never_fetched_admits_no_entry_read(self):
        await self.reconcile()
        self.assert_closed()

    async def test_an_expired_registry_closes_the_entry_read(self):
        await self.publish()
        self.now = admission.NOW + admission.timedelta(days=400)
        await self.reconcile()
        self.assert_closed()


class GetSingleSenderSweepTests(unittest.TestCase):
    def test_the_sender_set_is_exactly_the_reviewed_one(self):
        found = {
            path.relative_to(ENGINEERING).as_posix()
            for path in ENGINEERING.rglob("*.py")
            if SEND.search(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(found, set(SENDERS))

    def test_every_sender_sits_under_a_lease_that_declares_the_read(self):
        for module, (profile_id, leases) in SENDERS.items():
            with self.subTest(module=module):
                self.assertIn(GET_SINGLE_CHECK, checks(profile_id))
                for lease in leases:
                    self.assertIn(profile_id, lease())


def store_bytes(root: Path) -> dict[str, bytes]:
    """Every plan, task, child, manifest and lock record, byte for byte."""

    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class NoF3RefusalTests(unittest.IsolatedAsyncioTestCase):
    """L-E3 C: the service has no F3 runtime, so nothing can hold the lease."""

    _harness = lifecycle21a.GovernedOperationalLifecycleTests
    asyncSetUp = _harness.asyncSetUp
    asyncTearDown = _harness.asyncTearDown
    grant = _harness.grant
    apply_as = _harness.apply_as

    async def test_an_approved_config_entry_reload_refuses_outside_f3(self):
        created = await self.service.create_config_entry_reload_plan(entry_id=ENTRY_ID)
        plan = await self.grant(created)
        self.assertIsNone(self.service.f3_runtime)
        planning = self.lifecycle.planning_count
        root = Path(self.temp.name) / "plans"
        before = store_bytes(root)

        with self.assertRaises(GovernanceError) as raised:
            await self.apply_as("hamcp695-no-f3", plan)

        error = raised.exception
        self.assertEqual(error.code, ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(error.details["reason_code"], "core_authority_unavailable")
        self.assertEqual(error.details["required_action"], "active_f3_execution_required")
        self.assertIs(error.details["execution_state_persisted"], False)
        self.assertIs(error.details["provider_dispatch_occurred"], False)
        self.assertEqual(self.lifecycle.dispatch_count, 0)
        # No preflight entry read either.
        self.assertEqual(self.lifecycle.planning_count, planning)
        self.assertEqual(store_bytes(root), before)
        self.assertIsNone(self.service.task_repository.get_for_plan(plan["plan_id"]))

    async def test_an_approved_domain_reload_still_applies_outside_f3(self):
        created = await self.service.create_reload_plan(reload_target="automation")
        plan = await self.grant(created)

        await self.apply_as("hamcp695-domain", plan)

        self.assertEqual(self.lifecycle.dispatch_count, 1)

    def test_only_a_reload_refuses_on_an_entry_shaped_target(self):
        # PR777-R2-01: an add-on slug or automation id can look like an
        # entry id; only a controlled reload of one refuses outside F3.
        for operation in ChangeOperation:
            plan = SimpleNamespace(
                operation=operation, target_id=ENTRY_ID, operations=[]
            )
            with self.subTest(operation=operation.value):
                if operation is ChangeOperation.CONTROLLED_RELOAD:
                    with self.assertRaises(GovernanceError) as raised:
                        self.service._refuse_dormant_profile_without_f3(plan)
                    self.assertEqual(
                        raised.exception.details["reason_code"],
                        "core_authority_unavailable",
                    )
                else:
                    self.service._refuse_dormant_profile_without_f3(plan)


class F3ApprovalPinTests(f3_integration._OperationalActivationBase):
    """L-E3 P1 moves only the no-F3 refusal; F3 still checks approval first.

    F3 ``_initialize`` refuses a plan without a valid external approval as
    APPROVAL_HASH_MISMATCH, before any task, lock or dispatch.
    """

    asyncSetUp = f3_integration.F3OperationalActivationTests.asyncSetUp

    async def test_an_unapproved_reload_with_f3_stops_at_the_approval_check(self):
        cases = {
            "config entry": lambda: self.service.create_config_entry_reload_plan(
                entry_id=ENTRY_ID
            ),
            "domain": lambda: self.service.create_reload_plan(reload_target="automation"),
        }
        self.assertIsNotNone(self.service.f3_runtime)
        for name, create in cases.items():
            with self.subTest(reload=name):
                plan = (await create())["plan"]
                with self.assertRaises(GovernanceError) as raised:
                    await self.service.apply(plan["plan_id"], plan["plan_hash"])
                self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
                self.assertEqual(self.lifecycle.dispatch_count, 0)
                self.assertIsNone(self.service.task_repository.get_for_plan(plan["plan_id"]))



class PlanRowGatewayTests(unittest.IsolatedAsyncioTestCase):
    """PR777-R1-03 (a): only the entry read withheld; every other row profile admitted.

    The compiled 2026.9 runtime admits the row's other profiles and, since
    the entry read is runtime-only, never that one.  The admitted side, on a
    fresh registry, is in RegistryAuthorityTests.
    """

    async def asyncTearDown(self):
        from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities

        replace_dynamic_upstream_capabilities((), {})

    async def _gateway(self, evidence):
        runtime, _source = await core9.Core20269RuntimeTests()._runtime(
            core9._snapshot("2026.9.1", evidence=evidence)
        )
        app = core9._RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )
        return gateway, app, runtime

    async def test_only_the_entry_read_withheld_refuses_before_the_provider(self):
        evidence = [
            item
            for item in core9._core_2026_9_evidence(version="2026.9.1")
            if item["capability_id"] != PROFILE
        ]
        gateway, app, runtime = await self._gateway(evidence)
        row = static_tool_requirements(TOOL, {})
        others = tuple(profile for profile in row if profile != PROFILE)
        self.assertTrue(others)
        self.assertTrue(runtime.route_status(others)["available"])
        self.assertFalse(runtime.route_status((PROFILE,))["available"])

        refused = await core9.Core20269StaticRouteTests._call(
            gateway, TOOL, {"entry_id": ENTRY_ID}
        )

        self.assertIn(b"CoreCapabilityUnavailable", refused)
        self.assertEqual(app.calls, [])
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)



class EntryReadCore:
    """A Core that admits every profile except, while withheld, the entry read.

    The ``tests/test_hamcp346_storage_helper_edits.py`` ``StorageHelperCore``
    pattern: each F3 lease names the real ``f3_requirements`` of the prepared
    operation, and every issued authority is revalidated against the current
    admitted set.
    """

    def __init__(self, *, withheld: bool) -> None:
        self.withheld = withheld
        self.f3_leases: list[tuple[str, ...]] = []

    def _admits(self, requirements) -> bool:
        return not (self.withheld and PROFILE in set(requirements))

    async def reconcile_once(self, reason):
        return None

    def route_status(self, capability_ids, **_):
        return {"available": bool(capability_ids) and self._admits(capability_ids)}

    def acquire_f3(self, prepared, plan_created_at=None):
        requirements = tuple(f3_requirements(prepared))
        self.f3_leases.append(requirements)
        if not self._admits(requirements):
            return None
        return SimpleNamespace(requirements=requirements)

    def consume(self, authority):
        return ("synthetic-commit",)

    def revalidate(self, authority, commits):
        return self._admits(authority.requirements)

    def release(self, authority):
        return True

    def finish(self, commits):
        return True


class F3CoreLeaseApplyTests(f3_integration._OperationalActivationBase):
    """PR777-R1-03 (b): a governed F3 apply with a Core runtime wired.

    ``OperationalExecutionAdapter.prepare`` builds the prepared operation, and
    the F3 preflight acquires its Core lease before the adapter's first read,
    so a withheld entry read refuses before the entry is read
    (``planning_count``) or the reload is sent (``dispatch_count``).
    """

    asyncSetUp = f3_integration.F3OperationalActivationTests.asyncSetUp

    def wire(self, *, withheld):
        core = EntryReadCore(withheld=withheld)
        self.runtime.core_runtime = core
        return core

    async def test_an_approved_config_entry_reload_applies_when_admitted(self):
        plan = await self._grant(
            await self.service.create_config_entry_reload_plan(entry_id=ENTRY_ID)
        )
        core = self.wire(withheld=False)

        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "succeeded_verified")
        self.assertEqual(self.lifecycle.dispatch_count, 1)
        self.assertTrue(core.f3_leases)
        self.assertTrue(all(PROFILE in lease for lease in core.f3_leases))

    async def test_an_approved_config_entry_reload_refuses_when_withheld(self):
        plan = await self._grant(
            await self.service.create_config_entry_reload_plan(entry_id=ENTRY_ID)
        )
        core = self.wire(withheld=True)
        planning = self.lifecycle.planning_count

        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.lifecycle.dispatch_count, 0)
        # No preflight entry read either: the lease refused first.
        self.assertEqual(self.lifecycle.planning_count, planning)
        self.assertEqual(len(core.f3_leases), 1)
        self.assertIn(PROFILE, core.f3_leases[0])

    async def test_a_domain_reload_still_applies_when_the_entry_read_is_withheld(self):
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        core = self.wire(withheld=True)

        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "succeeded_verified")
        self.assertEqual(self.lifecycle.dispatch_count, 1)
        self.assertTrue(core.f3_leases)
        self.assertFalse(any(PROFILE in lease for lease in core.f3_leases))

    async def test_an_unapproved_reload_with_core_wired_stops_at_the_approval_check(self):
        # F3ApprovalPinTests with Core wired and the entry read withheld.
        core = self.wire(withheld=True)
        plan = (
            await self.service.create_config_entry_reload_plan(entry_id=ENTRY_ID)
        )["plan"]
        with self.assertRaises(GovernanceError) as raised:
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
        self.assertEqual(self.lifecycle.dispatch_count, 0)
        self.assertEqual(core.f3_leases, [])
        self.assertIsNone(self.service.task_repository.get_for_plan(plan["plan_id"]))


if __name__ == "__main__":
    unittest.main()
