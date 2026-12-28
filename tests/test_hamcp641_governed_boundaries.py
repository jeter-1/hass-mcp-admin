"""HAMCP-641: where the native dashboard save can and cannot be reached.

Class tests, one mutant per guard, on a synthetic in-memory Core
(``FakeCoreDashboards``). No network and no live Home Assistant.

- the sender is built and called from exactly one place each (reachability);
- every pre-send refusal of the gateway sends nothing and reads nothing more;
- a Core generation retired during the gateway's own re-read cannot authorize
  the send;
- a dashboard plan made before the native save (v1 authority, ha-mcp setter)
  is refused by name at apply and never reaches a write;
- the capability profile keeps the no-exclusion, never-auto contract.
"""
import ast
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]

PACKAGE = ROOT / 'hass_mcp_engineering_beta' / 'ha_mcp_engineering'

from ha_mcp_engineering.errors import DashboardProviderError, ErrorCode, GovernanceError
from ha_mcp_engineering.f3_dashboard import constants as dashboard_constants
from ha_mcp_engineering.f3_dashboard.gateway import DashboardExecutionGateway
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
from ha_mcp_engineering.governance import service as governance_service
from ha_mcp_engineering.governance.models import ChangeOperation
from test_hamcp177_dashboard_write_admission import BEFORE, URL_PATH, Harness, peer

AFTER = {'title': 'After', 'views': []}


def calls_of(path, name):
    """Source lines that call an attribute or name called ``name`` in ``path``."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            called = target.attr if isinstance(target, ast.Attribute) else getattr(target, 'id', None)
            if called == name:
                hits.append(node.lineno)
    return hits


def attributes_named(path, name):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == name]


class SenderReachability(unittest.TestCase):
    """The saver is constructed once and called once, both in fixed modules."""

    def modules_calling(self, name):
        found = {}
        for path in sorted(PACKAGE.rglob('*.py')):
            hits = calls_of(path, name)
            if hits:
                found[str(path.relative_to(PACKAGE))] = hits
        return found

    def test_the_saver_is_constructed_only_where_the_application_wires_it(self):
        self.assertEqual(set(self.modules_calling('CoreDashboardSaver')), {'application.py'})

    def test_the_governed_provider_is_constructed_only_by_the_application(self):
        self.assertEqual(set(self.modules_calling('GovernedDashboardProvider')), {'application.py'})

    def test_the_saver_attribute_is_used_only_by_the_gateway_write(self):
        # ``<anything>.saver.save(...)``: the one place a save is sent.
        used = {}
        for path in sorted(PACKAGE.rglob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            hits = [
                n.lineno for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and n.attr == 'save'
                and isinstance(n.value, ast.Attribute) and n.value.attr == 'saver'
            ]
            if hits:
                used[str(path.relative_to(PACKAGE))] = hits
        self.assertEqual(set(used), {'f3_dashboard/gateway.py'})
        self.assertEqual(len(used['f3_dashboard/gateway.py']), 1)
        # The provider that holds the saver is built only by the application.
        holders = {
            str(path.relative_to(PACKAGE))
            for path in sorted(PACKAGE.rglob('*.py'))
            if attributes_named(path, 'saver')
        }
        self.assertEqual(holders, {'f3_dashboard/gateway.py', 'providers/core_dashboard.py'})

    def test_the_dashboard_gateway_write_is_called_only_by_the_f3_child_adapter(self):
        callers = set()
        for path in sorted((PACKAGE / 'f3_dashboard').rglob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'write'
                    and isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == 'gateway'
                ):
                    callers.add(str(path.relative_to(PACKAGE)))
        self.assertEqual(callers, {'f3_dashboard/adapter.py'})

    def test_no_registered_tool_module_names_the_gateway_write_or_the_saver(self):
        for path in sorted((PACKAGE / 'tools').rglob('*.py')):
            text = path.read_text(encoding='utf-8')
            for forbidden in ('CoreDashboardSaver', 'GovernedDashboardProvider', '.saver'):
                self.assertNotIn(forbidden, text, f'{path.name} reaches the dashboard save')


class ProfileContract(unittest.TestCase):
    def test_the_save_profile_is_admitted_by_capability_checks_with_no_exclusion(self):
        from ha_mcp_engineering.ha_core_readmission import registry as registry_module
        from ha_mcp_engineering.ha_core_readmission.profiles import CORE_RUNTIME_CAPABILITY_PROFILES

        self.assertEqual(registry_module.CAPABILITY_CHECK_EXCLUSIONS, frozenset())
        self.assertTrue(all(p.auto_eligible for p in CORE_RUNTIME_CAPABILITY_PROFILES))
        matches = [p for p in CORE_RUNTIME_CAPABILITY_PROFILES
                   if p.capability_id == 'core.dashboard_configuration_operation']
        self.assertEqual(len(matches), 1)

    def test_only_the_save_profile_can_send_the_save(self):
        source = (PACKAGE / 'ha_core_readmission' / 'profiles.py').read_text(encoding='utf-8')
        lines = source.splitlines()
        sites = [n for n, line in enumerate(lines) if '"lovelace/config/save"' in line]
        self.assertEqual(len(sites), 2, sites)
        roles = []
        capability = None
        for site in sites:
            above = lines[:site]
            capability = next(
                line.strip().strip(',').strip('"') for line in reversed(above)
                if line.strip().startswith('"core.'))
            key = next(
                line.strip() for line in reversed(above)
                if line.strip().startswith(('"never_sent"', '"write"', '"commands"')))
            roles.append((capability, key.split(':')[0]))
        self.assertEqual(roles, [
            ('core.dashboard_metadata_operation', '"never_sent"'),
            ('core.dashboard_configuration_operation', '"commands"'),
        ])

    def test_the_gateway_requires_both_dashboard_profiles_to_be_admitted(self):
        from ha_mcp_engineering.f3_dashboard import provider as dashboard_provider
        text = (PACKAGE / 'f3_dashboard' / 'gateway.py').read_text(encoding='utf-8')
        self.assertIn('route_status', text)
        self.assertIn('SETTER_PROFILE_ID', text)
        self.assertEqual(dashboard_provider.SETTER_PROFILE_ID, 'core.dashboard_configuration_operation')


class GatewayBoundaryTests(Harness):
    async def gateway(self, core):
        provider, _service, _runtime = await self.stack(core)
        gateway = DashboardExecutionGateway(provider, response_limit=60_000)
        pre = await gateway.preread(url_path=URL_PATH)
        return gateway, pre

    def write(self, gateway, pre, **override):
        arguments = dict(
            url_path=URL_PATH,
            configuration=deepcopy(AFTER),
            config_hash=pre.config_hash,
            expected_provider_authority_evidence_hash=pre.operational_identity.authority.evidence_hash,
        )
        arguments.update(override)
        return gateway.write(**arguments)

    async def assert_not_sent(self, core, gateway, pre, reads_after=None, **override):
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(gateway, pre, **override)
        self.assertEqual(core.save_count, 0)
        self.assertEqual(core.saved, [])
        self.assertEqual(core.configuration, BEFORE)
        self.assertIs(caught.exception.details['upstream_dispatch_occurred'], False)
        self.assertEqual(caught.exception.details['provider_failure_kind'], 'setter_not_sent')
        if reads_after is not None:
            self.assertEqual(core.read_count, reads_after)
        return caught.exception.details

    async def test_the_control_sends_exactly_one_save(self):
        core = peer()
        gateway, pre = await self.gateway(core)
        await self.write(gateway, pre)
        self.assertEqual(core.save_count, 1)
        self.assertEqual(core.configuration, AFTER)

    async def test_a_retirement_during_the_re_read_sends_nothing(self):
        core = peer()
        gateway, pre = await self.gateway(core)

        async def retire(count):
            self.core_ok = False
        core.on_read = retire
        details = await self.assert_not_sent(core, gateway, pre)
        self.assertEqual(details['reason'], 'dashboard_save_requires_governed_dispatch')
        self.assertEqual(core.read_count, 2)  # the pre-read and the one re-read

    async def test_a_core_that_stops_admitting_the_profiles_during_the_re_read_sends_nothing(self):
        core = peer()
        gateway, pre = await self.gateway(core)

        async def withdraw(count):
            core.available = False
        core.on_read = withdraw
        details = await self.assert_not_sent(core, gateway, pre)
        self.assertEqual(details['reason'], 'dashboard_save_profile_not_admitted')

    async def test_authority_drift_is_refused_before_any_re_read(self):
        core = peer()
        gateway, pre = await self.gateway(core)
        before = core.read_count
        details = await self.assert_not_sent(
            core, gateway, pre, reads_after=before,
            expected_provider_authority_evidence_hash='0' * 64)
        self.assertEqual(details['reason'], 'dashboard_provider_authority_changed')

    async def test_a_dashboard_changed_after_the_pre_read_is_refused(self):
        core = peer()
        gateway, pre = await self.gateway(core)
        core.configuration = {'title': 'Edited elsewhere', 'views': []}
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(gateway, pre)
        self.assertEqual(core.save_count, 0)
        self.assertEqual(core.configuration['title'], 'Edited elsewhere')
        self.assertEqual(caught.exception.details['reason'], 'dashboard_changed_before_save')

    async def test_no_installed_dispatch_authority_is_refused_before_any_read(self):
        core = peer()
        gateway, pre = await self.gateway(core)
        self.telemetry.core_dispatch_authorizer = None
        before = core.read_count
        details = await self.assert_not_sent(core, gateway, pre, reads_after=before)
        self.assertEqual(details['reason'], 'dashboard_save_requires_governed_dispatch')

    async def test_an_unadmitted_core_is_refused_before_any_read(self):
        core = peer()
        gateway, pre = await self.gateway(core)
        core.available = False
        before = core.read_count
        details = await self.assert_not_sent(core, gateway, pre, reads_after=before)
        self.assertEqual(details['reason'], 'dashboard_save_profile_not_admitted')

    async def test_closed_argument_refusals_read_and_send_nothing(self):
        core = peer()
        gateway, pre = await self.gateway(core)
        before = core.read_count
        for label, override in (
            ('default dashboard', {'url_path': 'default'}),
            ('malformed url_path', {'url_path': 'Not A Path'}),
            ('empty url_path', {'url_path': ''}),
            ('non-string url_path', {'url_path': None}),
            ('string config', {'configuration': 'title: After'}),
            ('list config', {'configuration': []}),
            ('none config', {'configuration': None}),
        ):
            with self.subTest(label):
                await self.assert_not_sent(core, gateway, pre, reads_after=before, **override)

    async def test_a_yaml_dashboard_is_refused_after_the_re_read(self):
        core = peer(mode='yaml')
        gateway = DashboardExecutionGateway(
            (await self.stack(core))[0], response_limit=60_000)
        with self.assertRaises(Exception):
            await gateway.preread(url_path=URL_PATH)
        self.assertEqual(core.save_count, 0)

    async def test_a_failed_send_is_never_retried_and_no_other_route_is_used(self):
        for reject in ('reject_write', 'commit_then_lose_reply', 'commit_then_reject'):
            with self.subTest(reject):
                core = peer()
                getattr(core, reject)()
                gateway, pre = await self.gateway(core)
                with self.assertRaises(DashboardProviderError) as caught:
                    await self.write(gateway, pre)
                self.assertEqual(core.save_count, 1)
                details = caught.exception.details
                self.assertNotEqual(details['provider_failure_kind'], 'setter_not_sent')
                self.assertIsNot(details.get('upstream_dispatch_occurred'), False)
                self.assertEqual(set(core.names()), {'lovelace/config', core.SAVE})


class PreChangePlanTests(Harness):
    """A dashboard plan made when the save went through ha-mcp cannot apply."""

    async def legacy_plan(self, core, approve=True):
        _provider, service, runtime = await self.stack(core)
        # The plan is written the way it was before 641: the ha-mcp provider
        # and setter names in its evidence.  Only its creation (and, when
        # ``approve``, its approval) runs with those names; the closed refusal
        # is switched off for exactly that stretch by moving the sentinels it
        # compares against.
        legacy = {
            'NATIVE_DASHBOARD_PROVIDER': dashboard_constants.PRE_NATIVE_DASHBOARD_PROVIDER,
            'NATIVE_SETTER_COMMAND': dashboard_constants.PRE_NATIVE_DASHBOARD_TOOL,
        }
        with patch.multiple(governance_service, **legacy), \
                patch.multiple(f3_runtime_module,
                               PRE_NATIVE_DASHBOARD_PROVIDER='sentinel-provider',
                               PRE_NATIVE_DASHBOARD_TOOL='sentinel-tool'):
            if approve:
                created = await self.plan(service)
            else:
                created = await service.create_dashboard_update_plan(
                    title='Rename synthetic dashboard', description='Bounded update.',
                    url_path=URL_PATH,
                    patch_operations=[{'operation_id': 'rename', 'operation': 'replace',
                                       'path': '/title', 'value': 'After'}],
                    expiration_minutes=30)
        return service, runtime, created

    async def test_the_plan_names_the_retired_setter(self):
        core = peer()
        service, _runtime, created = await self.legacy_plan(core, approve=False)
        stored = service.repository.get(created['plan_id'])
        self.assertEqual(stored.operational.provider, 'upstream_dashboard')
        self.assertEqual(stored.operational.provider_capability_evidence['tool'],
                         'ha_config_set_dashboard')

    async def test_a_pre_change_plan_is_refused_at_approval_by_name(self):
        core = peer()
        service, _runtime, created = await self.legacy_plan(core, approve=False)
        with self.assertRaises(GovernanceError) as caught:
            service.approve(created['plan_id'], created['plan_hash'])
        self.assertEqual(caught.exception.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        self.assertEqual(caught.exception.details['reason'], 'dashboard_plan_predates_native_save')
        self.assertEqual(core.save_count, 0)

    async def test_an_approved_pre_change_plan_is_refused_at_apply_and_no_write_is_reached(self):
        core = peer()
        service, _runtime, created = await self.legacy_plan(core)
        reads = core.read_count
        with self.assertRaises(GovernanceError) as caught:
            result = await service.apply(created['plan_id'], created['plan_hash'])
            self.fail(f'apply returned {str(result)[:300]}')
        self.assertEqual(caught.exception.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        self.assertEqual(caught.exception.details['reason'], 'dashboard_plan_predates_native_save')
        self.assertEqual(core.save_count, 0)
        self.assertEqual(core.saved, [])
        self.assertEqual(core.configuration, BEFORE)
        self.assertEqual(core.read_count, reads)
        self.assertEqual(core.names(), ['lovelace/config'] * reads)
        self.balanced()

    async def test_the_same_plan_made_natively_applies(self):
        core = peer()
        _provider, service, _runtime = await self.stack(core)
        created = await self.plan(service)
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'succeeded_verified', result)
        self.assertEqual(core.save_count, 1)

    def test_a_v1_authority_in_a_stored_plan_is_refused_at_the_runtime_boundary(self):
        from ha_mcp_engineering.f3_dashboard.identity import LEGACY_PROVIDER_AUTHORITY_MODEL

        def plan_with(model):
            baseline = {'dashboard_operational_identity': {'authority': {'model': model}}}
            operational = type('Operational', (), {'baseline': baseline})()
            return type('Plan', (), {
                'operational': operational, 'plan_id': 'synthetic-plan',
                'operation': ChangeOperation.UPDATE_DASHBOARD,
            })()

        with self.assertRaises(GovernanceError) as caught:
            F3RuntimeIntegration._dashboard_provider_identity(plan_with(LEGACY_PROVIDER_AUTHORITY_MODEL))
        self.assertEqual(caught.exception.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        self.assertEqual(caught.exception.details['reason'], 'dashboard_plan_predates_native_save')
        # Any other unrecognized authority is an identity failure, never the
        # predates-native-save reason, and never accepted.
        with self.assertRaises(GovernanceError) as other:
            F3RuntimeIntegration._dashboard_provider_identity(plan_with('something-else'))
        self.assertNotEqual(other.exception.details.get('reason'), 'dashboard_plan_predates_native_save')


if __name__ == '__main__':
    unittest.main()
