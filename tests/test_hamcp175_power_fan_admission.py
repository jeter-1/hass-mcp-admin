"""HAMCP-175: dependency-scoped power/fan admission and truthful outcomes.

Converted from the PR #249 characterization and, in HAMCP-638, migrated from a
synthetic ha-mcp MCP peer to the native Core provider.  Power and fan no longer
reach Home Assistant through ``ha_get_state``, ``ha_list_services`` and
``ha_call_service``: the exact state is a Core REST read, the service table is
the WebSocket ``get_services`` reply and the one mutation is a closed
``call_service`` payload (``providers/native_control.py``).  Everything is
synthetic (``tests/native_control_fixtures.FakeHomeAssistant``): no endpoint,
token, household target or filesystem path is supplied.

What this file still proves: admission is scoped to the signed Core binding and
the connector authority (not to an upstream catalog), a retired authority never
reaches the one write, refusals stay bounded and truthful, a cancelled or
failed request keeps an honest task pointer, and an uncertain send is read back
and never replayed.  The ha-mcp catalog admission checks for these two controls
are gone with the mechanism; the whole-catalog validator, the dependency
validator and the read gateway, which still serve other surfaces, stay covered.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]

from core_registry_fixtures import CoreSigner, ProjectedCoreSource, core_entry, NOW
from native_control_fixtures import FakeHomeAssistant, SECRET
from support.core_gate import reconcile_through_gate
from support.retired_2_21 import (
    FORMER_INTERNAL_ONLY as INTERNAL_ONLY_DELEGATED_READS,
    RETIRED_BEFORE_LAST as RETIRED_DELEGATED_READS,
    lift_last_retirements_for_module,
)
from ha_mcp_engineering.clients import upstream_read
from ha_mcp_engineering.clients.mcp import DashboardTransportError
from ha_mcp_engineering.errors import ErrorCode, HomeAssistantUnavailableError, map_exception
from ha_mcp_engineering.fan.authority import FanCoreAuthority
from ha_mcp_engineering.fan.audit import request_summary as fan_audit_summary
from ha_mcp_engineering.fan.contracts import FanRefusal, FanRequest
from ha_mcp_engineering.fan.service import FanService, FAN_OPERATIONS
from ha_mcp_engineering.ha_core_readmission.registry import CoreReleaseRegistry
from ha_mcp_engineering.ha_core_readmission.runtime import CoreRuntime
from ha_mcp_engineering.power.contracts import PowerRequest, PowerRefusal, digest
from ha_mcp_engineering.power.service import PowerService, PowerCoreAuthority, POWER_OPERATIONS
from ha_mcp_engineering.power.service import request_summary as power_audit_summary
from ha_mcp_engineering.providers.upstream_fan import FanProvider
from ha_mcp_engineering.providers.upstream_power import PowerProvider
from ha_mcp_engineering.request_context import begin_request, end_request
from ha_mcp_engineering.tools.fan import control_fan
from ha_mcp_engineering.tools.governance import get_execution_task
from ha_mcp_engineering.tools.power import control_power
from ha_mcp_engineering.upstream_tool_policy import (
    load_reviewed_upstream_release_registry, validate_reviewed_release_catalog,
    validate_reviewed_release_dependencies,
)

EXTRAS = ('ha_config_get_yaml', 'ha_list_files', 'ha_read_file')
# The three ha-mcp tools the retired typed-control path named.  They remain the
# dependency validator's input for the dashboard surface, so the tuple lives here.
RETIRED_CONTROL_TOOLS = ('ha_get_state', 'ha_list_services', 'ha_call_service')
KINDS = {
    'power': (PowerProvider, PowerRefusal, PowerService, PowerCoreAuthority, POWER_OPERATIONS,
              control_power, 'switch.synthetic', 'ordinary_power_binding', 'power_outcome'),
    'fan': (FanProvider, FanRefusal, FanService, FanCoreAuthority, FAN_OPERATIONS,
            control_fan, 'fan.synthetic', 'ordinary_fan_binding', 'fan_outcome'),
}
# HAMCP-290: the delegated ha_get_hacs_info is retired on every reviewed
# release (Josh decision 2026-11-08), so exposure pins drop by one.
RETIRED_COUNT = len(RETIRED_DELEGATED_READS)
# HAMCP-501 W6 (G1, as relayed by the architect): the delegated ha_search is
# admitted internal-only behind native ha_search and never published.
INTERNAL_COUNT = len(INTERNAL_ONLY_DELEGATED_READS)


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()


def catalog(extra_names=(), *, version='9.2.0', protocol='2025-03-26'):
    """The committed 9.2.0 capture; still the input of the whole-catalog validator."""
    folder = ROOT / 'docs/evidence/upstream-read-compatibility'
    raw = json.loads((folder / 'ha-mcp-9.2.0.json').read_text())
    review = json.loads((folder / 'ha-mcp-9.2.0-contract-review.json').read_text())
    by_name = {tool['name']: tool for tool in raw['tools']}
    tools = [by_name[name] for name in review['runtime_catalog']['runtime_tool_order']]
    tools.extend({'name': name, 'description': 'Synthetic unreviewed tool; never called.',
                  'inputSchema': {'type': 'object', 'properties': {}}}
                 for name in extra_names)
    return upstream_read.McpReadCatalog(protocol, 'ha-mcp', version, tuple(deepcopy(tools)), 0)


def drifted(tools, name, component):
    tools = deepcopy(list(tools))
    tool = next(item for item in tools if item['name'] == name)
    if component == 'inputSchema':
        tool['inputSchema'] = {'type': 'object', 'properties': {}}
    elif component == 'description':
        tool['description'] = (tool.get('description') or '') + ' Synthetic drift.'
    elif component == 'annotations':
        tool['annotations'] = {**(tool.get('annotations') or {}), 'destructiveHint': True,
                               'title': 'Synthetic drift'}
    elif component == 'outputSchema':
        tool['outputSchema'] = {'type': 'object', 'properties': {'synthetic': {'type': 'string'}}}
    elif component == 'title':
        tool['title'] = 'Synthetic drift'
    else:
        raise AssertionError(component)
    return tools


COMPONENTS = ('inputSchema', 'description', 'annotations', 'outputSchema', 'title')


class Home(FakeHomeAssistant):
    """One synthetic Home Assistant holding the reviewed switch and fan, both on."""

    def __init__(self):
        super().__init__()
        self.add_switch('switch.synthetic', 'on')
        self.add_fan('fan.synthetic', 'on', 50)

    def percentage(self):
        return self.states['fan.synthetic']['attributes']['percentage']

    def state(self, entity_id):
        return self.states[entity_id]['state']

    def write_calls(self):
        return [payload for kind, payload in self.calls if kind == 'call_service']


class Harness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = NOW
        self.telemetry, token = begin_request('synthetic-HAMCP-175')
        self.addCleanup(end_request, token)
        signer = CoreSigner()  # ephemeral test key; no production signing material
        entries = [core_entry(v, typed_operations=True) for v in ('2026.10.0', '2026.10.1')]
        for entry in entries:
            entry['image_index_digest'] = 'sha256:' + sha256(('synthetic-' + entry['version']).encode()).hexdigest()
        raw = signer.journal_raw(entries=entries)
        async def fetch(*args):
            return raw
        self.registry = CoreReleaseRegistry(enabled=True, public_key=signer.public_key_base64,
            cache_path=self.root / 'registry.json', fetcher=fetch, now=lambda: NOW)
        self.core = CoreRuntime()
        self.source = ProjectedCoreSource(self.registry, '2026.10.1', typed_operations=True)
        self.core.configure(object(), source=self.source, release_registry=self.registry)
        await self.core.reconcile_once('startup')

    def operation(self, kind='power', *, action='turn_off'):
        provider_type, _, service_type, core_type, _, _, entity, binding, _ = KINDS[kind]
        home = Home()
        service = service_type(self.root / uuid.uuid4().hex, home.provider(provider_type),
                               core_type(self.core), now=lambda: self.clock)
        self.addAsyncCleanup(service.close)
        return home, service, self.request(kind, action=action)

    def request(self, kind, *, action='turn_off', operation_id=None):
        request_type = PowerRequest if kind == 'power' else FanRequest
        request = request_type(entity_id=KINDS[kind][6], action=action,
                               operation_id=operation_id or f'{int(NOW.timestamp())}-{uuid.uuid4().hex}')
        setattr(self.telemetry, KINDS[kind][7], digest(request.model_dump()))
        return request

    async def public_call(self, home, service, request):
        kind = 'power' if isinstance(service, PowerService) else 'fan'
        runtime, tool = KINDS[kind][4], KINDS[kind][5]
        with patch.object(runtime, 'service', service):
            return json.loads(await tool(**request.model_dump()))

    async def read_task(self, service, task_id):
        runtime = POWER_OPERATIONS if isinstance(service, PowerService) else FAN_OPERATIONS
        with patch.object(runtime, 'service', service):
            return json.loads(await get_execution_task(task_id))

    def assert_pre_save_refusal(self, result, home, service, request, category):
        kind = 'power' if isinstance(service, PowerService) else 'fan'
        self.assertFalse(result['success'], result)
        self.assertEqual(result['error_code'], 'provider_unavailable', result)
        self.assertFalse(result['retryable'])
        self.assertIn(f'{kind}_{category}', json.dumps(result))
        self.assertNotIn('task_id', result['metadata'])
        self.assertEqual(result['metadata']['operation_id'], request.operation_id)
        self.assertEqual(result['metadata']['stage'], 'preparation_failed')
        self.assertEqual(result['metadata']['dispatch'], 'no_dispatch')
        self.assertEqual(result['metadata']['reconciliation'], 'no_task')
        self.assertEqual(home.write_calls(), [])
        self.assertEqual(home.writes, 0)
        self.assertIsNone(service.load(request.task_id))
        self.assertEqual(service.health()['receipt_count'], 0)
        self.assertEqual(service.locks.records(), ())
        self.assertEqual(self.telemetry.audit_context[KINDS[kind][8]], 'preparation_failed_no_task')
        self.assertNotIn('task_id', self.telemetry.audit_context)
        self.assertNotIn(SECRET, json.dumps(result))


class DependencyScopedAdmission(Harness):
    async def test_succeeds_on_both_core_versions_and_same_id_never_redispatches(self):
        # Was test_stock_77_...: the 77-tool upstream catalog is gone; admission
        # is the signed Core binding alone.
        for kind in KINDS:
            for version in ('2026.10.0', '2026.10.1'):
                with self.subTest(kind=kind, core=version):
                    self.source.version = version
                    # HAMCP-215 H1: a version change retires the generation;
                    # restoration passes the background gate.
                    await reconcile_through_gate(self.core)
                    home, service, request = self.operation(kind)
                    result = await self.public_call(home, service, request)
                    self.assertEqual(result.get('data', {}).get('state'), 'succeeded_verified', result)
                    self.assertEqual(result['data']['core_binding']['version'], version)
                    self.assertEqual(result['metadata']['task_id'], request.task_id)
                    self.assertEqual(home.writes, 1)
                    replay = await self.public_call(home, service, request)
                    self.assertEqual(replay['data'], result['data'])
                    read = await self.read_task(service, request.task_id)
                    self.assertEqual(read['data']['state'], 'succeeded_verified')
                    self.assertEqual(home.writes, 1)
                    self.assertEqual(service.locks.records(), ())

    async def test_each_control_sends_one_closed_native_payload_and_replays_nothing(self):
        # Replaces the 80-tool test: the single write is the closed Core payload.
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                result = await self.public_call(home, service, request)
                self.assertEqual(result.get('data', {}).get('state'), 'succeeded_verified', result)
                self.assertEqual(home.writes, 1)
                arguments = request.arguments()
                self.assertEqual(home.sent, [{'type': 'call_service', 'domain': arguments['domain'],
                                              'service': arguments['service'],
                                              'target': {'entity_id': arguments['entity_id']}}])
                # Only the exact state read, the service table and the one write ever occur.
                self.assertEqual({kind_ for kind_, _ in home.calls},
                                 {'get_state', 'get_services', 'call_service'})
                self.assertEqual([call for call in home.calls if call[0] == 'call_service'].__len__(), 1)
                replay = await self.public_call(home, service, request)
                self.assertEqual(replay['data'], result['data'])
                read = await self.read_task(service, request.task_id)
                self.assertEqual(read['data']['state'], 'succeeded_verified')
                self.assertEqual(home.writes, 1)
                self.assertEqual(service.locks.records(), ())

    async def test_fan_percentage_dispatches_exact_arguments_once(self):
        home, service, request = self.operation('fan')
        request = FanRequest(entity_id='fan.synthetic', action='set_percentage', percentage=30,
                             operation_id=f'{int(NOW.timestamp())}-{uuid.uuid4().hex}')
        self.telemetry.ordinary_fan_binding = digest(request.model_dump())
        result = await self.public_call(home, service, request)
        self.assertEqual(result.get('data', {}).get('state'), 'succeeded_verified', result)
        self.assertEqual((home.writes, home.state('fan.synthetic'), home.percentage()), (1, 'on', 30))
        self.assertEqual(home.sent[0]['service'], 'set_percentage')
        self.assertEqual(home.sent[0]['service_data'], {'percentage': 30})

    async def test_read_subset_still_exposes_28_and_does_not_admit_extras_or_writes(self):
        from mcp.server.fastmcp import FastMCP
        from ha_mcp_engineering import capabilities
        from ha_mcp_engineering.providers.upstream_read_gateway import UpstreamReadGateway
        from test_ha_mcp_production_readmission import _settings
        from support.ha_mcp_captures import ReceiptTransport920  # HAMCP-437
        for name in ('_DYNAMIC_UPSTREAM_CAPABILITIES', '_UPSTREAM_READ_GATEWAY_SUMMARY'):
            self.enterContext(patch.object(capabilities, name, deepcopy(getattr(capabilities, name))))
        gateway = UpstreamReadGateway()
        gateway.configure(replace(_settings('synthetic-no-key'), ha_mcp_release_registry_enabled=False),
                          transport=ReceiptTransport920(catalog(EXTRAS).tools))
        await gateway.initialize(FastMCP('synthetic-investigation'))
        tools = gateway._registered_tool_registry.snapshot()
        # 25 base reads plus the three exact-bound platform reads (HAMCP-129).
        # HAMCP-290; HAMCP-501 W6; HAMCP-652: the yaml read is not among the
        # 28, the other retired reads are. HAMCP-690: nor is the held
        # ha_get_operation_status.
        retired_in_base = RETIRED_DELEGATED_READS - {'ha_config_get_yaml', 'ha_get_operation_status'}
        self.assertEqual(len(tools), 28 - len(retired_in_base) - INTERNAL_COUNT)
        self.assertEqual(len(tools), 2)  # HAMCP-860: 3 -> 2, ha_get_app retired (native); HAMCP-730: 17 -> 3, the 11 gap-row reads, ha_eval_template, ha_get_overview and ha_get_integration retired in 2.17
        self.assertFalse(RETIRED_DELEGATED_READS & set(tools))
        self.assertFalse(INTERNAL_ONLY_DELEGATED_READS & set(tools))
        self.assertEqual(set(gateway._internal), set(INTERNAL_ONLY_DELEGATED_READS))
        self.assertIn('ha_get_system_health', set(tools))
        self.assertNotIn('ha_get_app', set(tools))  # HAMCP-860: served natively
        self.assertFalse(set(EXTRAS).intersection(tools))
        self.assertNotIn('ha_call_service', tools)
        # HAMCP-638: the gateway no longer mints a typed-control authority token.
        for name in ('power_provider_authority_token', 'fan_provider_authority_token',
                     'helper_provider_authority_token'):
            self.assertFalse(hasattr(gateway, name), name)

    async def test_whole_catalog_validator_is_unchanged_and_no_provider_validates_a_catalog(self):
        release = load_reviewed_upstream_release_registry().by_version['9.2.0']
        for extras in ((), EXTRAS, (EXTRAS[0],)):
            c = catalog(extras)
            result = validate_reviewed_release_catalog(release,
                observed_server_name=c.server_name, observed_upstream_version=c.server_version,
                observed_protocol_version=c.protocol_version, tools=c.tools)
            self.assertEqual(result.valid, not extras)
            self.assertEqual(result.additional_tool_count, len(extras))
        for provider_type in (PowerProvider, FanProvider):
            self.assertFalse(hasattr(provider_type, 'validate_catalog'), provider_type)
            self.assertFalse(hasattr(provider_type, 'releases'), provider_type)


class AdmissionRefusals(Harness):
    def test_dependency_helper_preserves_release_identity_and_contract_components(self):
        # Still the dashboard's dependency-scoped admission (providers/upstream_dashboard.py).
        release = load_reviewed_upstream_release_registry().by_version['9.2.0']
        c = catalog(EXTRAS)
        def check(rel=release, *, name='ha-mcp', version='9.2.0', protocol='2025-03-26',
                  tools=c.tools, required=RETIRED_CONTROL_TOOLS):
            return validate_reviewed_release_dependencies(rel, observed_server_name=name,
                observed_upstream_version=version, observed_protocol_version=protocol,
                tools=tools, required_tools=required)
        self.assertTrue(check())
        self.assertFalse(check(replace(release, revoked=True)))
        self.assertFalse(check(name='other'))
        self.assertFalse(check(version='9.1.2'))
        self.assertFalse(check(protocol='2024-11-05'))
        self.assertFalse(check(required=()))
        self.assertFalse(check(required=('ha_get_state', 'ha_get_state')))
        self.assertFalse(check(required=('ha_read_file',)))  # no reviewed contract
        self.assertFalse(check(replace(release, runtime_contract_fingerprint_model='synthetic-model')))
        for component in COMPONENTS:
            self.assertFalse(check(tools=tuple(drifted(c.tools, 'ha_call_service', component))), component)

    async def test_retirement_between_discovery_and_dispatch_never_writes(self):
        # The ha-mcp session-rotation and provider-authority-token cases are gone
        # with the mechanism; the connector binding and Core generation remain.
        for kind in KINDS:
            for retired in ('connector', 'core'):
                with self.subTest(kind=kind, retired=retired):
                    self.source.version = '2026.10.1'
                    await reconcile_through_gate(self.core)
                    home, service, request = self.operation(kind)
                    async def retire():
                        # The second get_services is the pre-dispatch revalidation,
                        # the last read before the one write.
                        if retired == 'connector':
                            setattr(self.telemetry, KINDS[kind][7], None)
                        else:
                            self.source.version = '2026.10.0'
                            await self.core.reconcile_once('synthetic-core-change')
                    home.at('get_services', 2, retire)
                    result = await self.public_call(home, service, request)
                    self.assertNotEqual(result.get('data', {}).get('state'), 'succeeded_verified', result)
                    self.assertEqual(home.write_calls(), [])
                    self.assertEqual(home.writes, 0)
                    self.assertNotIn(SECRET, json.dumps(result))
                    await asyncio.gather(*list(service.active.values()), return_exceptions=True)
                    self.assertEqual(service.locks.records(), ())


class TruthfulRefusal(Harness):
    async def test_before_dispatch_refusal_stays_bounded_and_no_core_call_is_made(self):
        # Was the grouped before-dispatch test; the ha-mcp transport grouping is
        # gone, the bounded category and "no Core read after a refused authorize" remain.
        for kind in KINDS:
            refusal = KINDS[kind][1]
            home = Home()
            provider = home.provider(KINDS[kind][0])
            def authorize():
                raise refusal(f'{kind}_connector_authorization_required')
            with self.subTest(kind=kind):
                with self.assertRaises(refusal) as caught:
                    await provider.state(KINDS[kind][6], authorize)
                self.assertEqual(str(caught.exception), f'{kind}_connector_authorization_required')
                self.assertEqual(home.calls, [])

    def test_operation_error_mapper_unwraps_only_a_sole_typed_leaf(self):
        # The remaining ha-mcp transport (read gateway, dashboard) still groups errors.
        validator = upstream_read.CatalogValidationFailure(PowerRefusal('power_provider_contract_mismatch'))
        before = upstream_read.BeforeDispatchFailure(ValueError(SECRET))
        mapper = upstream_read.McpReadGatewayTransport._map_operation_error
        self.assertIs(mapper(ExceptionGroup('g', [validator])), validator)
        self.assertIs(mapper(BaseExceptionGroup('g', [ExceptionGroup('n', [before])])), before)
        for ambiguous in (ExceptionGroup('g', [validator, OSError(SECRET)]),
                          ExceptionGroup('g', [validator, before]),
                          ExceptionGroup('g', [OSError(SECRET)])):
            mapped = mapper(ambiguous)
            self.assertIsInstance(mapped, DashboardTransportError)
            self.assertNotIn(SECRET, str(mapped))
        cancelled = asyncio.CancelledError()
        self.assertIs(mapper(cancelled), cancelled)

    def test_admission_refusals_map_to_non_retryable_provider_unavailable(self):
        for kind in KINDS:
            refusal = KINDS[kind][1]
            for category in ('provider_identity_unavailable', 'provider_contract_mismatch',
                             'provider_admission_failed', 'provider_unavailable', 'provider_timeout'):
                code, message, retryable, _ = map_exception(refusal(f'{kind}_{category}'))
                self.assertEqual((code, retryable), (ErrorCode.PROVIDER_UNAVAILABLE, False))
                self.assertEqual(message, f'{kind}_{category}')  # code-owned category only
            for category in ('provider_precondition_failed', 'operation_id_expired', 'dispatch_refused'):
                code, _, _, _ = map_exception(refusal(f'{kind}_{category}'))
                self.assertEqual(code, ErrorCode.INVALID_REQUEST)

    async def test_native_core_read_failure_before_save_is_a_classified_refusal_with_no_task(self):
        # Was test_real_transport_failure_keeps_transport_semantics: the discovery
        # failure is now a lost Core WebSocket, classified and bounded, never a
        # raw transport error and never a task.
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                home.services_error = HomeAssistantUnavailableError(SECRET)
                result = await self.public_call(home, service, request)
                self.assert_pre_save_refusal(result, home, service, request, 'provider_unavailable')

    def audit_summary(self, kind):
        """The exact typed projections routing's audit finalizer emits."""
        return (power_audit_summary if kind == 'power' else fan_audit_summary)(self.telemetry)

    async def cancel_pre_save(self, kind):
        self.telemetry.audit_context.clear()
        home, service, request = self.operation(kind)
        entered = asyncio.Event()
        async def hang():
            entered.set()
            await asyncio.Event().wait()
        home.at('get_services', 1, hang)
        pending = asyncio.create_task(self.public_call(home, service, request))
        async with asyncio.timeout(10):
            await entered.wait()
        self.assertFalse(pending.done())
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        return home, service, request

    async def test_cancellation_propagates_without_a_task_or_refusal(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = await self.cancel_pre_save(kind)
                self.assertIsNone(service.load(request.task_id))
                self.assertEqual(service.locks.records(), ())
                self.assertEqual(home.writes, 0)
                self.assertEqual(home.write_calls(), [])
                # Durable-state cleanup ran before the cancellation propagated.
                summary = self.audit_summary(kind)
                self.assertNotIn('task_id', summary)
                self.assertEqual(summary[KINDS[kind][8]], 'preparation_failed_no_task')
                self.assertEqual(summary['operation_id'], request.operation_id)
                self.assertNotIn('task_id', self.telemetry.audit_context)
                # No retry authority: the same unsaved ID stays a fresh request.
                self.assertIsNone(self.telemetry.error_code)

    async def test_cancelled_pre_save_audit_has_no_phantom_pointer(self):
        # Reviewer probe (PR #250 R1 at 5f12e1e), retained as a regression.
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = await self.cancel_pre_save(kind)
                self.assertEqual(home.writes, 0)
                self.assertIsNone(service.load(request.task_id))
                self.assertNotIn('task_id', self.audit_summary(kind))

    async def test_cancellation_after_declaration_save_keeps_the_truthful_pointer(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.telemetry.audit_context.clear()
                home, service, request = self.operation(kind)
                release = asyncio.Event()
                entered = asyncio.Event()
                async def hold():
                    entered.set()
                    await release.wait()
                home.at('call_service', 1, hold)
                # The execution outlives the request, so its readback must
                # still reach the synthetic Core after the call is cancelled.
                pending = asyncio.create_task(self.public_call(home, service, request))
                async with asyncio.timeout(10):
                    await entered.wait()
                self.assertFalse(pending.done())
                self.assertIsNotNone(service.load(request.task_id))
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                summary = self.audit_summary(kind)
                self.assertEqual(summary['task_id'], request.task_id)
                self.assertEqual(summary[KINDS[kind][8]], 'request_failed_reconcile_task')
                release.set()
                async with asyncio.timeout(10):
                    while request.task_id in service.active:
                        await asyncio.sleep(0.01)
                read = await self.read_task(service, request.task_id)
                self.assertEqual(read['data']['task_id'], request.task_id, read)
                self.assertEqual(read['data']['state'], 'succeeded_verified', read)
                replay = await self.public_call(home, service, request)
                self.assertEqual(replay['metadata']['task_id'], request.task_id)
                self.assertEqual(home.writes, 1)
                self.assertEqual(service.locks.records(), ())

    async def test_before_dispatch_persistence_failure_never_writes(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                def fail(*args, **kwargs):
                    raise OSError(SECRET)
                with patch.object(service.executions, 'commit_dispatch_intent', fail):
                    result = await self.public_call(home, service, request)
                text = json.dumps(result)
                self.assertNotIn(SECRET, text)
                self.assertNotEqual(result.get('data', {}).get('state'), 'succeeded_verified', result)
                self.assertEqual(home.write_calls(), [])
                self.assertEqual(home.writes, 0)
                # A declaration exists, so the pointer is truthful and stays.
                self.assertIsNotNone(service.load(request.task_id))
                self.assertEqual(result['metadata']['task_id'], request.task_id)
                self.assertEqual(service.locks.records(), ())
                replay = await self.public_call(home, service, request)
                self.assertNotEqual(replay.get('data', {}).get('state'), 'succeeded_verified', replay)
                self.assertEqual(home.writes, 0)

    async def test_uncertain_post_intent_response_loss_is_read_back_and_never_replayed(self):
        for kind in KINDS:
            for mode in ('timeout', 'lost', 'transport'):
                with self.subTest(kind=kind, mode=mode):
                    home, service, request = self.operation(kind)
                    home.mode = mode  # the effect lands, the reply does not
                    result = await self.public_call(home, service, request)
                    self.assertEqual(home.writes, 1)
                    self.assertTrue(result['success'], result)
                    self.assertFalse(result['data']['provider_response_received'])
                    self.assertTrue(result['data']['dispatch_intent_recorded'])
                    self.assertEqual(result['metadata']['task_id'], request.task_id)
                    self.assertNotIn(SECRET, json.dumps(result))
                    # Read-only readback proves the effect; nothing is replayed.
                    read = await self.read_task(service, request.task_id)
                    self.assertEqual(read['data']['state'], 'succeeded_verified', read)
                    await self.public_call(home, service, request)
                    self.assertEqual(home.writes, 1)
                    self.assertEqual(service.locks.records(), ())


class RefusedBeforeContact(Harness):
    async def test_public_timing_never_reports_an_unattempted_exchange(self):
        home, service, request = self.operation('power')
        setattr(self.telemetry, 'ordinary_power_binding', None)  # refused before contact
        result = await self.public_call(home, service, request)
        self.assertFalse(result['success'])
        self.assertFalse(result['timing']['upstream_attempted'])
        self.assertEqual(result['timing']['upstream_request_count'], 0)
        self.assertEqual(home.calls, [])


class TaskGuidance(Harness):
    async def test_same_id_is_reconciliation_only_once_a_declaration_exists(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                home.services_error = HomeAssistantUnavailableError(SECRET)
                refused = await self.public_call(home, service, request)
                self.assert_pre_save_refusal(refused, home, service, request, 'provider_unavailable')
                read = await self.read_task(service, request.task_id)
                self.assertFalse(read['success'])
                # No tombstone: Core restored, the same fresh ID proceeds once,
                # and only then becomes reconciliation-only.
                home.services_error = None
                retried = await self.public_call(home, service, request)
                self.assertEqual(retried.get('data', {}).get('state'), 'succeeded_verified', retried)
                self.assertEqual(retried['metadata']['task_id'], request.task_id)
                await self.public_call(home, service, request)
                self.assertEqual(home.writes, 1)
                self.assertEqual(service.locks.records(), ())

    async def test_expired_id_after_pre_save_failure_refuses_without_pointer_or_dispatch(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.clock = NOW
                home, service, request = self.operation(kind)
                home.services_error = HomeAssistantUnavailableError(SECRET)
                await self.public_call(home, service, request)
                self.clock = NOW + timedelta(seconds=301)
                home.services_error = None
                expired = await self.public_call(home, service, request)
                self.assertFalse(expired['success'])
                self.assertIn('operation_id_expired', json.dumps(expired))
                self.assertEqual(expired['metadata']['reconciliation'], 'no_task')
                self.assertNotIn('task_id', expired['metadata'])
                self.assertEqual(home.writes, 0)
                self.assertIsNone(service.load(request.task_id))
                self.clock = NOW

    async def test_rebound_id_after_saved_task_never_dispatches_and_keeps_pointer(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                await self.public_call(home, service, request)
                self.assertEqual(home.writes, 1)
                rebound = self.request(kind, action='turn_on', operation_id=request.operation_id)
                result = await self.public_call(home, service, rebound)
                self.assertFalse(result['success'])
                self.assertIn('operation_id_rebound', json.dumps(result))
                self.assertEqual(result['metadata']['task_id'], request.task_id)
                self.assertEqual(home.writes, 1)
                self.assertEqual(service.locks.records(), ())

    async def test_unknown_durable_state_keeps_the_conservative_pointer(self):
        home, service, request = self.operation('power')
        with patch.object(PowerService, '_path', side_effect=OSError(SECRET)):
            guidance = service.failure_guidance(request)
        self.assertEqual(guidance, {'task_id': request.task_id, 'reconciliation': 'get_execution_task'})


if __name__ == '__main__':
    unittest.main()
