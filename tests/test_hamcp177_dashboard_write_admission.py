"""HAMCP-177, rebuilt for HAMCP-641: the governed dashboard write on Core's own save.

Before 641 this module drove the ha-mcp dashboard setter through a synthetic MCP
peer and tested its dependency-scoped admission. That route is retired: the one
write is Core's ``lovelace/config/save`` (``CoreDashboardSaver``), reached only
through the governed approved-plan path. The semantics that outlive the route
are kept here, on a synthetic Core: stale refusal before dispatch, one send per
plan, exact read-back decides, a lost or rejected reply is never retried, and a
refusal after the saved intent reports that no save was sent.

Every dashboard is a disposable synthetic dict. No network, no live Home
Assistant. The real dashboard provider, gateway, governance service and F3
runtime run against ``FakeCoreDashboards``.
"""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]

from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.errors import DashboardProviderError, ErrorCode, GovernanceError
from ha_mcp_engineering.f3_dashboard.adapter import _provider_failure_projection
from ha_mcp_engineering.f3_dashboard.gateway import DashboardExecutionGateway
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.request_context import begin_request, end_request
from f3_dashboard_support import FakeCoreDashboards
from f3_operational_fixtures import SendsAndDrops
from test_dashboard_update_mvp import (
    _UnusedConfigurationGateway,
)

# The one Core command the governed write sends (HAMCP-641).
SETTER = FakeCoreDashboards.SAVE
# The retired ha-mcp names, kept only to show they are never reached.
RETIRED_SETTER, RETIRED_GUIDE = 'ha_config_set_dashboard', 'ha_get_skill_guide'
SECRET = 'synthetic-private-exception-text'
URL_PATH = 'operations'
BEFORE = {'title': 'Before', 'views': []}


def peer(configuration=None, **kwargs):
    return FakeCoreDashboards(deepcopy(configuration or BEFORE), url_path=URL_PATH, **kwargs)


# HAMCP-177 R1 display fields for a proven unsent setter after saved intent.
NO_CALL_FIELDS = {
    'provider_dispatch_occurred': False,
    'dispatch_performed': False,
    'setter_call_not_sent': True,
    'changed_by_engineering': False,
    'intent_recorded': True,
    'attempt_counts_basis': 'saved_dispatch_intent_no_setter_call',
}


class Harness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.telemetry, token = begin_request('synthetic-HAMCP-177')
        self.addCleanup(end_request, token)
        self.core_ok = True
        # Production installs the request-bound Core dispatch authority in the
        # tool route; these service-level tests install the same thing.
        self.telemetry.core_dispatch_authorizer = self.authorizer

    def authorizer(self):
        return self.core_ok

    async def stack(self, core, name='plans'):
        gateway = DashboardExecutionGateway(core.provider, response_limit=60_000)
        storage = self.root / name
        service = ChangeGovernanceService(
            ChangePlanRepository(storage), _UnusedConfigurationGateway(),
            AuditLogger(str(self.root / f'{name}-audit.jsonl'), 'synthetic-access-secret'),
            dashboard_gateway=gateway)
        runtime = F3RuntimeIntegration(
            service=service, storage_root=str(storage),
            configuration_gateway=_UnusedConfigurationGateway(), backup_gateway=None,
            lifecycle_gateway=None, dashboard_gateway=gateway,
            retention_days=90)
        service.f3_runtime = runtime
        await runtime.recover_once('startup')
        return core.provider, service, runtime

    async def plan(self, service, value='After', operation_id='rename'):
        created = await service.create_dashboard_update_plan(
            title='Rename synthetic dashboard', description='Bounded existing-dashboard update.',
            url_path=URL_PATH,
            patch_operations=[{'operation_id': operation_id, 'operation': 'replace',
                               'path': '/title', 'value': value}],
            expiration_minutes=30)
        pending = service.approve(created['plan_id'], created['plan_hash'])
        _review, csrf = await service.issue_external_csrf(created['plan_id'], pending['challenge_id'])
        await service.decide_external_approval(
            plan_id=created['plan_id'], challenge_id=pending['challenge_id'],
            expected_plan_hash=created['plan_hash'], approval_kind=pending['approval_kind'],
            approval_action=pending['approval_action'], csrf_nonce=csrf, decision='approve',
            approver_principal='home_assistant_admin_ingress:synthetic-reviewer')
        return created

    async def planned(self, core, name='plans'):
        provider, service, runtime = await self.stack(core, name)
        created = await self.plan(service)
        return provider, service, runtime, created

    def child(self, runtime, task_id):
        declarations = runtime.children.declarations_for_task(task_id)
        self.assertEqual(len(declarations), 1)
        return runtime.children.get(declarations[0]['child_id']).to_dict()

    def diagnostics(self, child):
        return {code for event in child['events'] for code in event['diagnostic_codes']}

    def balanced(self):
        self.assertEqual(self.telemetry.upstream_active_requests, 0)

    def audit(self, name):
        return [json.loads(line) for line in
                (self.root / f'{name}-audit.jsonl').read_text().splitlines()]

    def assert_no_call_fields_absent(self, service, result, name, replay=None):
        # Control: whenever the save was sent (or nothing proves it was
        # not), every existing field and value is unchanged.
        stored = service.task_repository.get(result['task_id'])
        sent = bool(stored.dispatched_at or stored.provider_attempts)
        self.assertTrue(sent)
        view = service.get_execution_task(result['task_id'])
        surfaces = [result, result['execution_task'], view, *view['f3_children']]
        if replay is not None:
            surfaces.append(replay)
        for surface in surfaces:
            added = (set(NO_CALL_FIELDS) - {'provider_dispatch_occurred', 'attempt_counts_basis'}) | {'dispatch_count_basis'}
            self.assertFalse(added & set(surface), surface)
            # HAMCP-181 §2.4.1: a sent surface names the saved-intent basis.
            self.assertEqual(surface.get('attempt_counts_basis'), 'saved_dispatch_intent', surface)
        for surface in (result, *([replay] if replay is not None else [])):
            self.assertIs(surface['provider_dispatch_occurred'], sent)
        for entry in self.audit(name):
            self.assertNotIn('setter_call_not_sent', json.dumps(entry))
            self.assertNotIn('dispatch_performed', entry)


class NativeGovernedApply(Harness):
    async def test_governed_write_sends_exactly_one_save_with_the_closed_arguments(self):
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'succeeded_verified', result)
        self.assertEqual(core.save_count, 1)
        (payload,) = core.saved
        self.assertEqual(set(payload), {'type', 'url_path', 'config'})
        self.assertEqual((payload['type'], payload['url_path']), (SETTER, URL_PATH))
        self.assertEqual(payload['config']['title'], 'After')
        self.assertEqual(core.configuration['title'], 'After')
        # The exact read-back, not the None reply, decided the outcome.
        self.assertIn('exact_readback_verified', self.diagnostics(self.child(runtime, result['task_id'])))
        self.balanced()

    async def test_the_save_drops_the_index_also_when_its_reply_is_lost(self):
        """2.21.1 test 9 (HAMCP-962): dashboard content."""
        for name in ('answered', 'lost'):
            with self.subTest(reply=name):
                core = peer()
                _p, service, _runtime, created = await self.planned(core, name)
                if name == 'lost':
                    core.commit_then_lose_reply()
                steps = SendsAndDrops(self)
                steps.watch(core.saver, '_command')
                result = await service.apply(created['plan_id'], created['plan_hash'])
                self.assertEqual(result['task_state'], 'succeeded_verified', result)
                steps.assert_each_send_dropped(1)

    async def test_stale_dashboard_fails_before_dispatch(self):
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        core.configuration['title'] = 'External edit'
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'failed_pre_dispatch', result)
        self.assertEqual(core.save_count, 0)
        self.assertEqual(core.configuration['title'], 'External edit')

    async def test_concurrent_duplicate_apply_dispatches_at_most_once(self):
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        results = await asyncio.gather(
            service.apply(created['plan_id'], created['plan_hash']),
            service.apply(created['plan_id'], created['plan_hash']),
            return_exceptions=True)
        self.assertEqual(core.save_count, 1)
        self.assertTrue(any(isinstance(item, dict) and item.get('task_state') == 'succeeded_verified'
                            for item in results), results)

    async def test_second_plan_restores_the_original_configuration_exactly(self):
        core = peer()
        original = deepcopy(core.configuration)
        _p, service, runtime, created = await self.planned(core)
        self.assertEqual((await service.apply(created['plan_id'], created['plan_hash']))['task_state'],
                         'succeeded_verified')
        restored = await self.plan(service, value='Before', operation_id='restore')
        result = await service.apply(restored['plan_id'], restored['plan_hash'])
        self.assertEqual(result['task_state'], 'succeeded_verified', result)
        self.assertEqual(core.save_count, 2)
        self.assertEqual(core.configuration, original)

    async def test_lost_save_reply_is_read_back_without_redispatch(self):
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        core.commit_then_lose_reply()
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'succeeded_verified', result)
        self.assertEqual(core.save_count, 1)
        # Control: a sent save request never claims it was not sent.
        diagnostics = self.diagnostics(self.child(runtime, result['task_id']))
        self.assertIn('readback_only_recovery', diagnostics)
        self.assertNotIn('setter_call_not_sent', diagnostics)
        self.assertNotIn('provider_confirmed_no_mutation', diagnostics)
        replay = None
        try:
            await service.apply(created['plan_id'], created['plan_hash'])
        except GovernanceError as exc:
            replay = exc.details
        self.assertEqual(core.save_count, 1)
        self.assert_no_call_fields_absent(service, result, 'plans', replay)
        self.balanced()

    async def test_structured_rejection_with_unchanged_readback_is_not_a_mismatch(self):
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        core.reject_write()
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'failed_post_dispatch', result)
        self.assertEqual(core.save_count, 1)
        self.assertEqual(core.configuration['title'], 'Before')
        # Control: a sent-and-refused save is not reported as unsent.
        self.assertNotIn('setter_call_not_sent',
                         self.diagnostics(self.child(runtime, result['task_id'])))
        self.assertIs(result['provider_dispatch_occurred'], True)
        with self.assertRaises(GovernanceError) as caught:
            await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(caught.exception.code, ErrorCode.DUPLICATE_APPLY_ATTEMPT)
        self.assertEqual(core.save_count, 1)
        self.assert_no_call_fields_absent(service, result, 'plans', caught.exception.details)

    async def test_committed_but_failed_reply_never_retries(self):
        # The write lands, the reply says it failed: Engineering's exact
        # read-back, not the provider reply, decides the outcome.
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        core.commit_then_reject()
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'succeeded_verified', result)
        diagnostics = self.diagnostics(self.child(runtime, result['task_id']))
        self.assertTrue({'structured_provider_rejection_received', 'readback_only_recovery',
                         'exact_readback_verified'} <= diagnostics, diagnostics)
        self.assertEqual(core.save_count, 1)
        self.assertIs(result['provider_dispatch_occurred'], True)
        try:
            await service.apply(created['plan_id'], created['plan_hash'])
        except GovernanceError:
            pass
        self.assertEqual(core.save_count, 1)
        self.balanced()

    async def test_transport_failure_after_the_save_keeps_existing_fields(self):
        # Control: the save request is sent and its exchange then fails; nothing
        # proves it was not sent, so no no-call field appears.
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        core.save_error = ConnectionResetError('synthetic')
        core.save_changes_configuration = False
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(core.save_count, 1)
        self.assertNotIn('setter_call_not_sent',
                         self.diagnostics(self.child(runtime, result['task_id'])))
        self.assertIs(result['provider_dispatch_occurred'], True)
        replay = None
        try:
            await service.apply(created['plan_id'], created['plan_hash'])
        except GovernanceError as exc:
            replay = exc.details
        self.assertEqual(core.save_count, 1)
        self.assert_no_call_fields_absent(service, result, 'plans', replay)
        self.balanced()

    async def test_the_retired_ha_mcp_names_are_never_reached(self):
        core = peer()
        _p, service, _r, created = await self.planned(core)
        await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(set(core.names()) & {RETIRED_SETTER, RETIRED_GUIDE}, set())
        for entry in self.audit('plans'):
            self.assertNotIn(RETIRED_SETTER, json.dumps(entry))
            self.assertNotIn(RETIRED_GUIDE, json.dumps(entry))


class GovernedFlowRefusals(Harness):
    async def assert_pre_dispatch_refusal(self, core, runtime, result):
        self.assertEqual(result['task_state'], 'failed_pre_dispatch', result)
        child = self.child(runtime, result['task_id'])
        self.assertEqual(child['normalized_outcome'], 'preflight_rejected')
        self.assertTrue(child['terminal'])
        self.assertEqual(core.save_count, 0)
        self.assertEqual(core.configuration['title'], 'Before')
        self.balanced()

    def assert_confirmed_no_dispatch(self, core, runtime, result):
        # The refusal follows the saved dispatch intent, so the shared F3
        # phase stays post-intent (failed_post_dispatch). The child evidence
        # records that the save was never sent and nothing changed.
        self.assertEqual(result['task_state'], 'failed_post_dispatch', result)
        child = self.child(runtime, result['task_id'])
        self.assertEqual(child['normalized_outcome'], 'dispatch_failed_confirmed')
        self.assertTrue(child['terminal'])
        self.assertIsNotNone(child['dispatch_intent'])
        diagnostics = self.diagnostics(child)
        self.assertIn('setter_call_not_sent', diagnostics)
        self.assertIn('provider_confirmed_no_mutation', diagnostics)
        self.assertNotIn('readback_only_recovery', diagnostics)
        self.assertNotIn('exact_readback_mismatch', diagnostics)
        self.assertEqual(core.save_count, 0)
        self.balanced()

    def assert_no_call_reported(self, service, runtime, result, name):
        # Client-visible truth: the phase stays post-intent, but the apply
        # result, task read and audit state no save was sent.
        self.assertEqual(result['task_state'], 'failed_post_dispatch')
        for surface in (result, result['execution_task']):
            self.assertEqual({key: surface.get(key) for key in NO_CALL_FIELDS}, NO_CALL_FIELDS)
        self.assertFalse(result['redispatch_performed'])
        view = service.get_execution_task(result['task_id'])
        self.assertEqual({key: view.get(key) for key in NO_CALL_FIELDS}, NO_CALL_FIELDS)
        # Stored counters are unchanged and qualified, never read as a send.
        self.assertEqual(view['provider_attempt_count'], 1)
        [row] = view['f3_children']
        self.assertEqual(row['dispatch_count'], 1)
        self.assertIs(row['setter_call_not_sent'], True)
        self.assertEqual(row['dispatch_count_basis'], 'saved_dispatch_intent_no_setter_call')
        child_id = row['child_execution_id']
        entries = [entry for entry in self.audit(name)
                   if entry.get('child_execution_id') == child_id
                   and entry.get('outcome') == 'dispatch_result_recorded']
        self.assertEqual(len(entries), 1, self.audit(name))
        [entry] = entries
        self.assertIs(entry['setter_call_not_sent'], True)
        self.assertIs(entry['dispatch_performed'], False)
        self.assertEqual(entry['evidence_references']['reason_code'], 'setter_call_not_sent')

    async def assert_never_redispatched(self, core, service, runtime, created, result):
        saved = self.child(runtime, result['task_id'])
        with self.assertRaises(GovernanceError) as caught:
            await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(caught.exception.code, ErrorCode.DUPLICATE_APPLY_ATTEMPT)
        details = caught.exception.details
        self.assertEqual(details['task_state'], 'failed_post_dispatch')
        self.assertEqual({key: details.get(key) for key in NO_CALL_FIELDS}, NO_CALL_FIELDS)
        self.assertEqual(core.save_count, 0)
        stored = service.task_repository.get_for_plan(created['plan_id'])
        self.assertEqual(stored.task_id, result['task_id'])
        self.assertEqual(stored.state.value, 'failed_post_dispatch')
        replayed = self.child(runtime, result['task_id'])
        self.assertEqual(replayed['dispatch_intent'], saved['dispatch_intent'])
        self.assertEqual(replayed['dispatch_count'], saved['dispatch_count'])

    async def test_core_retirement_before_the_send_refuses_without_a_save(self):
        # Core's dispatch authority retires while the apply reads the
        # dashboard: the save is refused before it is sent.
        core = peer()
        _p, service, runtime, created = await self.planned(core)

        async def retire(count):
            self.core_ok = False
        core.on_read = retire
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(core.save_count, 0)
        self.assertNotEqual(result['task_state'], 'succeeded_verified', result)
        self.assertEqual(core.configuration['title'], 'Before')
        self.balanced()

    async def test_core_retirement_after_intent_reports_no_save_in_a_post_intent_phase(self):
        # The Core gate refuses at the send. The saved intent keeps the shared
        # F3 phase post-intent (failed_post_dispatch); the evidence says no save
        # request was sent and nothing changed.
        from test_hamcp181_proven_no_call_producers import at_intent
        core = peer()
        _p, service, runtime, created = await self.planned(core)

        def retire():
            self.core_ok = False
        with at_intent(retire):
            result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assert_confirmed_no_dispatch(core, runtime, result)
        self.assertEqual(core.configuration['title'], 'Before')
        self.assert_no_call_reported(service, runtime, result, 'plans')
        await self.assert_never_redispatched(core, service, runtime, created, result)

    async def test_authority_drift_after_intent_is_confirmed_without_dispatch(self):
        from test_hamcp181_proven_no_call_producers import at_intent
        core = peer()
        _p, service, runtime, created = await self.planned(core)

        def drift():
            core.core_runtime.current_observation.version = '2027.1.0'
        with at_intent(drift):
            result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assert_confirmed_no_dispatch(core, runtime, result)
        self.assertEqual(core.configuration['title'], 'Before')
        self.assert_no_call_reported(service, runtime, result, 'plans')
        await self.assert_never_redispatched(core, service, runtime, created, result)

    async def test_dashboard_changed_after_intent_is_confirmed_without_dispatch(self):
        from test_hamcp181_proven_no_call_producers import at_intent
        core = peer()
        _p, service, runtime, created = await self.planned(core)

        def edit():
            core.configuration = {'title': 'Before', 'views': [], 'external': True}
        with at_intent(edit):
            result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assert_confirmed_no_dispatch(core, runtime, result)
        # Core's own state is untouched: the outside edit survives.
        self.assertTrue(core.configuration['external'])
        self.assertEqual(core.configuration['title'], 'Before')

    async def test_apply_refuses_when_core_stops_admitting_the_profiles(self):
        core = peer()
        _p, service, _r, created = await self.planned(core)
        core.available = False
        result = await service.apply(created['plan_id'], created['plan_hash'])
        self.assertEqual(result['task_state'], 'failed_post_dispatch', result)
        self.assertIs(result['provider_dispatch_occurred'], False)
        self.assertEqual(core.save_count, 0)


class TruthfulRefusal(Harness):
    async def write(self, core):
        gateway = DashboardExecutionGateway(core.provider, response_limit=60_000)
        preread = await gateway.preread(url_path=URL_PATH)
        configuration = {'title': 'After', 'views': []}
        return await gateway.write(
            url_path=URL_PATH, configuration=configuration, config_hash=preread.config_hash,
            expected_provider_authority_evidence_hash=(
                preread.operational_identity.authority.evidence_hash))

    async def test_a_write_outside_the_dispatch_window_is_not_a_dispatch(self):
        core = peer()
        self.telemetry.core_dispatch_authorizer = lambda: False
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(core)
        self.assertEqual(caught.exception.details['upstream_dispatch_occurred'], False)
        self.assertEqual(caught.exception.details['reason'],
                         'dashboard_save_requires_governed_dispatch')
        self.assertNotIn(SECRET, json.dumps(caught.exception.details))
        self.assertEqual(core.save_count, 0)
        self.balanced()

    async def test_a_write_with_no_dispatch_authority_installed_is_not_a_dispatch(self):
        core = peer()
        self.telemetry.core_dispatch_authorizer = None
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(core)
        self.assertEqual(caught.exception.details['reason'],
                         'dashboard_save_requires_governed_dispatch')
        self.assertEqual(core.save_count, 0)

    async def test_a_write_when_core_does_not_admit_the_profiles_is_not_a_dispatch(self):
        core = peer()
        core.available = False
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(core)
        self.assertEqual(caught.exception.details['reason'], 'dashboard_save_profile_not_admitted')
        self.assertEqual(core.save_count, 0)

    def test_only_a_proven_unsent_save_is_reported_as_not_sent(self):
        for dispatched, expected in ((False, True), (True, False), (None, False)):
            with self.subTest(upstream_dispatch_occurred=dispatched):
                details = {'provider_failure_kind': 'protocol_or_transport_failure',
                           'provider_response_received': False}
                if dispatched is not None:
                    details['upstream_dispatch_occurred'] = dispatched
                _received, absent, codes, _hash = _provider_failure_projection(
                    DashboardProviderError(ErrorCode.UPSTREAM_DASHBOARD_CONNECTION_FAILED,
                                           details=details))
                self.assertEqual(absent, expected)
                self.assertEqual('setter_call_not_sent' in codes, expected)
                self.assertEqual('provider_confirmed_no_mutation' in codes, expected)
                self.assertEqual('readback_only_recovery' in codes, not expected)

    async def test_real_transport_loss_after_the_send_stays_dispatched(self):
        core = peer()
        core.commit_then_lose_reply()
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(core)
        self.assertEqual(caught.exception.details['provider_failure_kind'],
                         'transport_silence_or_response_loss')
        self.assertNotIn('upstream_dispatch_occurred', caught.exception.details)
        self.assertEqual(core.save_count, 1)
        self.balanced()

    async def test_a_structured_core_error_after_the_send_stays_dispatched(self):
        core = peer()
        core.reject_write()
        with self.assertRaises(DashboardProviderError) as caught:
            await self.write(core)
        self.assertIs(caught.exception.details['upstream_dispatch_occurred'], True)
        self.assertEqual(caught.exception.details['upstream_error_code'], 'ERROR')
        self.assertEqual(core.save_count, 1)

    async def test_cancellation_propagates_unchanged(self):
        core = peer()
        core.hang_save = True
        task = asyncio.ensure_future(self.write(core))
        for _ in range(500):
            if core.save_count:
                break
            self.assertFalse(task.done(), task.done() and task.exception())
            await asyncio.sleep(0.01)
        self.assertEqual(core.save_count, 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        # No retry after the cancelled send.
        self.assertEqual(core.save_count, 1)
        self.balanced()

    async def test_cancelled_governed_save_keeps_its_saved_intent_for_recovery(self):
        core = peer()
        _p, service, runtime, created = await self.planned(core)
        core.hang_save = True
        task = asyncio.ensure_future(service.apply(created['plan_id'], created['plan_hash']))
        for _ in range(500):
            if core.save_count:
                break
            self.assertFalse(task.done(), task.done() and task.exception())
            await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        stored = service.task_repository.get_for_plan(created['plan_id'])
        self.assertIsNotNone(stored)
        task_view = service.get_execution_task(stored.task_id)
        # Cancellation after the dispatch intent never claims a clean outcome.
        self.assertIsNone(task_view['terminal_outcome'], task_view)
        child = self.child(runtime, stored.task_id)
        self.assertEqual(child['state'], 'dispatching')
        self.assertIn('possibly_dispatched', self.diagnostics(child))
        self.assertNotIn('dispatch_failed_confirmed', self.diagnostics(child))
        self.assertEqual(core.save_count, 1)
        self.balanced()


if __name__ == '__main__':
    unittest.main()
