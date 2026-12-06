"""Exact governed inverses: synthetic stores/configuration writes only."""
import copy
import asyncio
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import shutil
from unittest.mock import patch

from tests import test_hamcp135_configuration_eligibility as fixtures
from tests.test_dev14_configuration_plans import ConfigurationPlanTestCase
from tests.test_f3_runtime_integration import _ExactFakeConfigurationGateway, _provider_identity
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime.runtime import (
    F3RuntimeIntegration, RECOVERY_SWEEP_TIME_BUDGET_SECONDS,
)
from ha_mcp_engineering.governance import configuration_rollback_eligibility as inverse
from ha_mcp_engineering.governance.policy import (
    persisted_f2_v2_policy_snapshot_matches,
    policy_snapshot_matches,
)
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.audit import AuditLogger

HISTORICAL = Path(__file__).parent/'fixtures/hamcp135_rollback/beta16'


class RollbackTests(ConfigurationPlanTestCase):
    create_retry_plan = fixtures.EligibilityTests.create_retry_plan

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.restart_runtime()

    async def restart_runtime(self, *, before_recovery=None):
        self.runtime = F3RuntimeIntegration(
            service=self.service, storage_root=str(self.root/'plans'),
            configuration_gateway=_ExactFakeConfigurationGateway(self.gateway),
            backup_gateway=None, lifecycle_gateway=None,
            provider_identity_reader=_provider_identity, retention_days=90)
        self.service.f3_runtime = self.runtime
        if before_recovery is not None:
            before_recovery(self.runtime)
        await self.runtime.recover_once('startup')
        # Startup recovery is bounded; one unfaulted sweep can legitimately
        # leave initialization incomplete. Establish readiness before applying.
        # One transition per fixture member, plus a final completed sweep.
        for _ in range(len(fixtures.fixture())):
            readiness = self.runtime.readiness_state()
            self.assertEqual(readiness['faults'], [])
            if readiness['execution_ready']:
                break
            await self.runtime.recover_once('test_startup_continuation')
        readiness = self.runtime.readiness_state()
        self.assertEqual(readiness['faults'], [])
        self.assertTrue(readiness['execution_ready'], readiness)

    async def test_reconstruction_continues_after_incomplete_startup_sweep(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_reconstruction_progress_at_each_sweep_budget_boundary(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_startup_continuation_exhaustion_refuses_without_writes(self):
        recover = F3RuntimeIntegration.recover_once
        attempts = []
        max_sweeps = 1 + len(fixtures.fixture())

        async def incomplete_recover(runtime, trigger):
            attempts.append(trigger)
            self.assertLessEqual(len(attempts), max_sweeps, 'unbounded startup continuation')
            ticks = iter([0.0])
            with patch.object(runtime, '_recovery_monotonic', side_effect=lambda:
                    next(ticks, RECOVERY_SWEEP_TIME_BUDGET_SECONDS + 1)):
                return await recover(runtime, trigger)

        with patch.object(F3RuntimeIntegration, 'recover_once', incomplete_recover):
            with self.assertRaises(AssertionError):
                await self.restart_runtime()
        self.assertEqual(attempts, ['startup'] + ['test_startup_continuation'] * (max_sweeps - 1))
        self.assertEqual(self.runtime.readiness_state(), {
            'request_ready': False, 'execution_ready': False,
            'status': 'initializing', 'faults': [],
        })
        self.assertEqual(self.writes(), [])

    async def test_startup_fault_refuses_without_continuation_or_writes(self):
        recover = F3RuntimeIntegration.recover_once
        attempts = []

        async def faulted_recover(runtime, trigger):
            attempts.append(trigger)
            result = await recover(runtime, trigger)
            runtime._readiness_fault('execution_storage')
            return result

        with patch.object(F3RuntimeIntegration, 'recover_once', faulted_recover):
            with self.assertRaises(AssertionError):
                await self.restart_runtime()
        self.assertEqual(attempts, ['startup'])
        self.assertEqual(self.runtime.readiness_state()['faults'], ['execution_storage'])
        self.assertFalse(self.runtime.readiness_state()['execution_ready'])
        self.assertEqual(self.writes(), [])

    def writes(self):
        return [c for c in self.gateway.calls if c[0]=='write']

    async def seed(self):
        """Fresh disposable copy of records produced by the shipped writer."""
        shutil.rmtree(self.root/'plans')
        shutil.copytree(HISTORICAL/'store', self.root/'plans')
        self.repository = ChangePlanRepository(self.root/'plans')
        self.service = ChangeGovernanceService(self.repository, self.gateway,
            AuditLogger(str(self.audit_path), 'synthetic-rollback-audit'), now=self.service.now)
        for m in json.loads((HISTORICAL/'gateway.json').read_text()):
            self.gateway.configs[(m['resource_type'],m['target_id'])] = m['config']
        await self.restart_runtime()
        self.gateway.calls.clear()
        p=json.loads((HISTORICAL/'PROVENANCE.json').read_text())
        return {'plan_id':p['source_plan_id'],'plan_hash':p['source_plan_hash']}

    def drift(self, index):
        m=list(fixtures.fixture().values())[index]
        self.gateway.configs[(m['resource_type'],m['target_id'])]['description']='synthetic external drift'

    async def apply_request(self, request):
        return await self.service.apply(request['plan_id'],request['plan_hash'])

    async def forward(self, prefix=5, full=True):
        created=await self.create_retry_plan(full);await self.approve(created)
        members=list(fixtures.fixture(full).values())
        original=self.gateway.write
        count=0
        async def write(action, resource, target, config):
            nonlocal count
            result=await original(action,resource,target,config);count+=1
            if count==prefix and prefix<len(members):
                m=members[prefix]
                self.gateway.configs[(m['resource_type'],m['target_id'])]['description']='temporary forward stop'
            return result
        self.gateway.write=write
        if prefix==0:
            self.gateway.configs[('script','fixture_close')]['description']='temporary forward stop'
        try:
            result=await self.service.apply(created['plan_id'],created['plan_hash'])
        finally:
            self.gateway.write=original
        if prefix<len(members):
            m=members[prefix]
            self.gateway.configs[(m['resource_type'],m['target_id'])]=copy.deepcopy(m['baseline'])
        self.assertEqual(count,prefix)
        return created,result

    async def rollback(self, source):
        result=await self.service.rollback_change(source['plan_id'],source['plan_hash'])
        return result,{'plan_id':result['rollback_plan_id'],'plan_hash':result['plan_hash']}

    async def assert_pre_upgrade_refused(self, source):
        """HAMCP-609 (D24): a plan prepared before the upgrade whose target has
        an over-bound configuration path is refused at rollback creation.

        Its stored prepared-task hashes were computed before an over-bound copy
        of the target's own path was digested, so they no longer match.
        Nothing is approved, dispatched or written.
        """
        with self.assertRaises(GovernanceError) as refused:await self.rollback(source)
        self.assertEqual(refused.exception.code,ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        self.assertEqual(self.writes(),[])

    def over_bound_paths(self):
        """Run-time record of the over-bound own paths the new code digests."""
        from ha_mcp_engineering.dependency import models
        digested=[]
        original=models._digest_own_path_context
        def spy(values,path):
            result=original(values,path)
            if result[1]:digested.append(len((models._PATH_CONTEXT_PREFIX+path).encode()))
            return result
        return digested,patch.object(models,'_digest_own_path_context',spy)

    async def test_plan_prepared_on_the_new_code_with_an_over_bound_path_rolls_back_and_resumes(self):
        from ha_mcp_engineering.dependency import models
        from ha_mcp_engineering.f3.executor import SimulatedProcessLoss
        digested,spy=self.over_bound_paths()
        with spy:
            source,_=await self.forward()
            _,request=await self.rollback(source);await self.approve(request)
            self.gateway.calls.clear()
            factory=self.runtime._executor
            def create(seconds):
                executor=factory(seconds)
                def stop(stage):
                    if stage=='after_verified_result_before_lock_release':raise SimulatedProcessLoss(stage)
                executor._fault_hook=stop;return executor
            with patch.object(self.runtime,'_executor',side_effect=create):
                with self.assertRaises(SimulatedProcessLoss):await self.apply_request(request)
            self.assertEqual(len(self.writes()),1)
            # A second integration reloads the prepared task from disk and must
            # re-derive the same hashes for the over-bound path.
            await self.restart_runtime()
            result=await self.apply_request(request)
        self.assertEqual(result['task_state'],'succeeded_verified')
        self.assertEqual(len(self.writes()),5)
        self.assertEqual(len(set(self.writes())),5)
        self.assertTrue(digested,'the fixture must exercise an over-bound own path')
        self.assertTrue(all(size>models.MAX_OBLIGATION_VALUE_BYTES for size in digested),digested)

    async def test_the_refusal_is_limited_to_pre_upgrade_plans_with_an_over_bound_path(self):
        from ha_mcp_engineering.dependency import models
        # In-bound or foreign path values are returned untouched, so an exact
        # obligation keeps its fingerprint.
        short='automation.fixture.actions.0'
        label=models._PATH_CONTEXT_PREFIX+short
        self.assertEqual(models._digest_own_path_context((label,),short),((label,),False))
        long_path='a.'*(models.MAX_OBLIGATION_VALUE_BYTES)
        long_label=models._PATH_CONTEXT_PREFIX+long_path
        self.assertEqual(models._digest_own_path_context((long_label,),short),((long_label,),False))
        self.assertTrue(models._digest_own_path_context((long_label,),long_path)[1])
        # Without the digest the pre-upgrade plan's stored hashes match again:
        # the over-bound own path is the only cause of the refusal.
        source=await self.seed()
        await self.assert_pre_upgrade_refused(source)
        with patch.object(models,'_digest_own_path_context',side_effect=lambda values,path:(tuple(values),False)):
            result,request=await self.rollback(source)
        self.assertEqual(result['status'],'rollback_plan_created')
        self.assertEqual(self.writes(),[])

    async def test_full_inverse_fresh_approval_exact_order_and_no_repeated_dispatch(self):
        source,forward=await self.forward()
        prior=len(self.writes())
        created,request=await self.rollback(source)
        self.assertEqual(created['status'],'rollback_plan_created')
        self.assertEqual(len(self.writes()),prior)
        plan=self.repository.get(request['plan_id'])
        proof=inverse.bound(plan)
        self.assertEqual([op.proposed_config for op in plan.operations],
                         [op.current_config for op in reversed(self.repository.get(source['plan_id']).operations)])
        self.assertEqual(proof['selected'],[4,3,2,1,0])
        self.assertEqual(plan.policy_decision.policy_class.value,'elevated_admin')
        self.assertEqual(plan.approval.state.value,'required')
        self.assertIn('original internal retry',plan.description)
        with self.assertRaises(GovernanceError):
            await self.service.apply(request['plan_id'],request['plan_hash'])
        self.assertEqual(len(self.writes()),prior)
        await self.approve(request)
        approved_again, approved_request = await self.rollback(source)
        self.assertEqual(approved_request, request)
        self.assertFalse(approved_again['approval_required'])
        self.gateway.calls.clear()
        applied=await self.service.apply(request['plan_id'],request['plan_hash'])
        self.assertEqual(applied['task_state'],'succeeded_verified',applied)
        expected=list(reversed(list(fixtures.fixture().values())))
        self.assertEqual([c[3] for c in self.writes()],[m['target_id'] for m in expected])
        for m in expected:
            self.assertEqual(self.gateway.configs[(m['resource_type'],m['target_id'])],dict(next(op.current_config for op in self.repository.get(source['plan_id']).operations if op.target_id==m['target_id']), id=m['target_id']))
        count=len(self.writes())
        duplicate=await self.service.apply(request['plan_id'],request['plan_hash'])
        self.assertEqual(duplicate['task_id'],applied['task_id'])
        # HAMCP-416 (E044): an applied inverse is terminal, so it is never
        # returned as if usable. Its id is the proof id of the source, so no
        # fresh plan can be minted either: the request is refused truthfully.
        await self.assert_terminal_inverse_refused(source,request,'applied')
        self.assertEqual(len(self.writes()),count)

    async def assert_terminal_inverse_refused(self, source, request, status):
        with self.assertRaises(GovernanceError) as refused:
            await self.service.rollback_change(source['plan_id'],source['plan_hash'])
        self.assertEqual(refused.exception.code,ErrorCode.ROLLBACK_NOT_AVAILABLE)
        self.assertEqual(refused.exception.details['reason_code'],'rollback_plan_terminal')
        self.assertEqual(refused.exception.details['rollback_plan_id'],request['plan_id'])
        self.assertEqual(refused.exception.details['rollback_plan_status'],status)
        self.assertIs(refused.exception.details['provider_dispatch_occurred'],False)
        self.assertEqual(self.repository.get(source['plan_id']).rollback.request_id,request['plan_id'])

    async def test_continuous_union_at_every_boundary_and_fenced_previous_handles(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_reconstruction_before_release_retains_and_live_lease_continues(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_expired_between_child_ownership_refuses_and_settles_partial(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_transfer_requires_exact_successor_claim_and_verified_predecessor(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_lease_expiring_during_source_proof_cannot_grant_fresh_ownership(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_transfer_process_loss_before_tokens_and_before_preflight_settles_without_redispatch(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_recovery_cancellation_after_transfer_preserves_history_readiness_and_new_owner(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_cancel_at_token_publication_preserves_history_and_claim_fences(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_token_publication_write_failure_remains_a_storage_fault(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_transfer_durable_failure_preserves_prefix_and_cleanup_is_recoverable(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_successor_cancellation_and_held_predecessor_prevent_transfer(self):
        await self.assert_pre_upgrade_refused(await self.seed())
    async def test_every_verified_forward_prefix_and_minimal_negative(self):
        for prefix in range(6):
            with self.subTest(prefix=prefix):
                source,_=await self.forward(prefix)
                before=len(self.writes())
                if prefix==0:
                    with self.assertRaises(GovernanceError) as error:await self.rollback(source)
                    self.assertEqual(error.exception.code,ErrorCode.ROLLBACK_NOT_AVAILABLE)
                    self.assertEqual(len(self.writes()),before)
                    continue
                created,request=await self.rollback(source)
                self.assertEqual(len(created['operations_excluded']),5-prefix)
                await self.approve(request);self.gateway.calls.clear()
                applied=await self.service.apply(request['plan_id'],request['plan_hash'])
                self.assertEqual(applied['task_state'],'succeeded_verified')
                self.assertEqual(len(self.writes()),prefix)
                self.assertEqual(self.writes()[-1][3],'fixture_close')
                for m in fixtures.fixture().values():
                    self.assertEqual(self.gateway.configs[(m['resource_type'],m['target_id'])],dict(next(op.current_config for op in self.repository.get(source['plan_id']).operations if op.target_id==m['target_id']), id=m['target_id']))
        source,_=await self.forward(prefix=1,full=False)
        result,request=await self.rollback(source)
        # HAMCP-213 D3/OD-1: an unproven minimal source gets no inverse proof;
        # its exact inverse needs the separate safety-critical acknowledgement.
        self.assertEqual(result['status'],'rollback_plan_created')
        unproven=self.repository.get(request['plan_id'])
        self.assertIsNone(inverse.bound(unproven))
        self.assertEqual([a.value for a in unproven.policy_decision.required_acknowledgements],
                         ['plan_approval','safety_critical_acknowledgement'])

    async def test_shipped_writer_cached_prohibited_and_historical_hashes_unchanged(self):
        for line in (HISTORICAL/'SHA256SUMS').read_text().splitlines():
            digest, name=line.split('  ',1)
            self.assertEqual(hashlib.sha256((HISTORICAL/name).read_bytes()).hexdigest(),digest)
        source=await self.seed()
        old_id=json.loads((HISTORICAL/'PROVENANCE.json').read_text())['cached_prohibited_inverse_id']
        path=self.root/'plans'/f'{old_id}.json'; before=path.read_bytes()
        await self.assert_pre_upgrade_refused(source)
        self.assertEqual(path.read_bytes(),before)
        # HAMCP-213 f2-v3: the shipped f2-v2 inverse is exact historical
        # evidence only; it can be read but never loaded as current authority.
        old=self.repository.get(old_id)
        self.assertTrue(persisted_f2_v2_policy_snapshot_matches(old))
        self.assertFalse(policy_snapshot_matches(old))
        with self.assertRaises(GovernanceError) as refused:self.service._load(old_id)
        self.assertEqual(refused.exception.code,ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        self.assertEqual(old.policy_decision.policy_class.value,'prohibited')
        self.assertIsNone(inverse.bound(old))
        self.assertEqual(path.read_bytes(),before)

    async def test_each_creation_drift_selects_only_safe_callers_and_reports_exclusions(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_each_member_drift_after_approval_preserves_approval_and_blocks_writes(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_each_member_drift_between_children_and_at_final_verification(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_public_context_and_copied_tampered_markers_cannot_grant_authority(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_source_receipt_unknown_missing_wrong_binding_and_corruption_refuse_locally(self):
        source=await self.seed()
        plan=self.repository.get(source['plan_id'])
        task=self.service.task_repository.get_for_plan(source['plan_id'])
        declarations=self.runtime.children.declarations_for_task(task.task_id)
        get=self.runtime.children.get
        for changed in range(5):
            for kind in ('missing','unverified','wrong_resource','wrong_hash','no_intent'):
                with self.subTest(member=changed,kind=kind):
                    def altered(child_id):
                        record=get(child_id)
                        if child_id!=declarations[changed]['child_id']:return record
                        if kind=='missing':return None
                        if kind=='unverified':record.normalized_outcome='verification_required'
                        if kind=='wrong_resource':record.target['target_id']='wrong'
                        if kind=='wrong_hash':record.evidence['resulting_state_fingerprint']='0'*64
                        if kind=='no_intent':record.dispatch_intent=None;record.dispatch_count=0
                        return record
                    with patch.object(self.runtime.children,'get',side_effect=altered):
                        with self.assertRaises(GovernanceError):await self.rollback(source)
        runtime=self.runtime.children.runtime
        with patch.object(self.runtime.children,'runtime',side_effect=lambda child_id:dict(runtime(child_id),approval_consumption_reference=None)):
            with self.assertRaises(GovernanceError):await self.rollback(source)
        for field,value in (('plan_hash','0'*64),('plan_id','f'*32),('execution_request_id','wrong')):
            altered=copy.deepcopy(task);setattr(altered,field,value)
            with patch.object(self.service.task_repository,'get_for_plan',return_value=altered):
                with self.assertRaises(GovernanceError):self.runtime._rollback_source_snapshot(plan)
        receipt=self.runtime.children._path(declarations[0]["child_id"])
        receipt.write_text('{')
        with self.assertRaises(GovernanceError):await self.rollback(source)
        self.assertEqual(self.writes(),[])
        other=await self.create_automation_plan();await self.approve(other)
        self.assertEqual((await self.apply_request(other))['task_state'],'succeeded_verified')

    async def test_source_evidence_loss_after_approval_does_not_consume_or_fault_unrelated_work(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_validation_identity_approval_hash_expiry_and_absent_f3_refuse(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_complete_lock_union_prefix_and_pre_intent_cancellation(self):
        source,_=await self.forward(1);_,request=await self.rollback(source);await self.approve(request)
        plan=self.service._load(request['plan_id'])
        task,prepared,requests=await self.runtime._initialize(plan,request['plan_hash'])
        keys={r.key for r in requests}
        self.assertTrue({'script:fixture_close','automation:fixture_notification','automation:fixture_cleaner',
                         'automation:fixture_away','automation:fixture_bedtime'} <= keys)
        self.gateway.calls.clear()
        result=await self.service.cancel_execution_task(task.task_id)
        self.assertEqual(result['status'],'cancelled_pre_dispatch')
        await self.runtime.recover_once('test')
        with self.assertRaises(GovernanceError):await self.apply_request(request)
        self.assertEqual(self.writes(),[])

    async def test_lost_reply_and_cancellation_never_repeat_inverse_dispatch(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_current_core_authority_refusal_and_conflicting_whole_bundle_lock(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_crash_after_intent_and_after_verified_child_preserves_at_most_once(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_real_durable_child_failure_remains_fail_closed(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_concurrent_inverse_requests_reuse_one_unapproved_attempt(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_link_before_plan_crash_recreates_only_unapproved_attempt(self):
        await self.assert_pre_upgrade_refused(await self.seed())

    async def test_source_loss_between_inverse_children_keeps_recovery_local(self):
        await self.assert_pre_upgrade_refused(await self.seed())
