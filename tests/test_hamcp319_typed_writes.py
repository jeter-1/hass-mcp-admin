"""HAMCP-319 Phase 2 typed power, fan and helper writes, on the native Core provider.

Design section 6.2 (typed-writes outcome matrix), section 1.2 rules 6-8 and
section 8.1 items 3, 5 and 6.  HAMCP-319 proved these on a synthetic ha-mcp 9.2.0
peer.  HAMCP-638 moved the three controls to the native Core provider
(``providers/native_control.py``): the exact state is a Core REST read, the
service table is the WebSocket ``get_services`` reply and the one mutation is a
closed ``call_service`` payload.  The matrix, the forwarding refusals and the
cancellation points are unchanged in meaning and now run against
``tests/native_control_fixtures.FakeHomeAssistant``; the real ``CoreRuntime``
still runs on an ephemeral signed registry.  No endpoint, household target,
credential or filesystem path is supplied.

What went with the ha-mcp mechanism (HAMCP-638): the 9.2.0 typed response
templates, schema validation of the ``ha_call_service`` arguments, the exact
catalog admission and the gateway authority token.  The empty ``changed_states``
shapes of a non-admin ha-mcp call have no Core equivalent; the matching
"accepted, readback decides" outcomes are kept as ``success`` and ``ack_only``.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests'), str(ROOT)]

from core_registry_fixtures import CoreSigner, ProjectedCoreSource, core_entry, NOW
from native_control_fixtures import FakeHomeAssistant, SECRET, SignedCore
from ha_mcp_engineering.errors import HomeAssistantUnavailableError
from ha_mcp_engineering.f3.executor import SharedOperationExecutor
from ha_mcp_engineering.fan.authority import FanCoreAuthority
from ha_mcp_engineering.fan.contracts import (FAN_NATIVE_CONTRACT, FAN_RELEASES, FAN_SEMANTIC_CONTRACTS,
                                              FanRefusal, FanRequest)
from ha_mcp_engineering.fan.service import FAN_OPERATIONS, FanService
from ha_mcp_engineering.ha_core_readmission.registry import CoreReleaseRegistry
from ha_mcp_engineering.ha_core_readmission.runtime import CoreRuntime
from ha_mcp_engineering.helper_value.contracts import (HELPER_NATIVE_CONTRACT, HELPER_RELEASES,
                                                       HELPER_SEMANTIC_CONTRACTS, HelperRefusal, HelperRequest)
from ha_mcp_engineering.helper_value.service import (HELPER_VALUE_OPERATIONS, HelperCoreAuthority,
                                                     HelperService, status_of)
from ha_mcp_engineering.power.contracts import (POWER_NATIVE_CONTRACT, POWER_RELEASES, POWER_SEMANTIC_CONTRACTS,
                                                PowerRefusal, PowerRequest, digest)
from ha_mcp_engineering.power.service import POWER_OPERATIONS, PowerCoreAuthority, PowerService
from ha_mcp_engineering.providers.upstream_fan import FanProvider
from ha_mcp_engineering.providers.upstream_helper_value import HelperProvider
from ha_mcp_engineering.providers.upstream_power import PowerProvider
from ha_mcp_engineering.request_context import begin_request, end_request
from ha_mcp_engineering.tools.fan import control_fan
from ha_mcp_engineering.tools.governance import get_execution_task
from ha_mcp_engineering.tools.helper import control_helper
from ha_mcp_engineering.tools.power import control_power
from ha_mcp_engineering.upstream_tool_policy import load_reviewed_upstream_release_registry

VERSIONS = ('9.2.0',)  # the legacy ha-mcp release rows, kept readable for recovery only
# Adjacent versions with no reviewed row; each stays absent from the legacy tables.
UNREVIEWED = ('9.2.1', '9.1.1', '9.0.0')
OPAQUE_ONLY = {'available': True, 'names': {'automation.acceptance_probe': 'Acceptance probe'},
               'binding': {'physical_consequence': 'unknown', 'exact_dependency_obligation_count': 0,
                           'coverage_complete': False, 'relevant_consumer_counts_by_class': {'opaque': 1},
                           'downstream_profiles': [{'automation_id': 'automation.acceptance_probe',
                                                    'evidence_class': 'opaque',
                                                    'physical_consequence': 'safety_critical'}]}}

FAMILIES = {
    'power': SimpleNamespace(
        provider=PowerProvider, refusal=PowerRefusal, service=PowerService, core=PowerCoreAuthority,
        operations=POWER_OPERATIONS, tool=control_power, request=PowerRequest, entity='switch.synthetic',
        action='turn_off', initial='on', binding='ordinary_power_binding', outcome='power_outcome',
        releases=POWER_RELEASES, semantic=POWER_SEMANTIC_CONTRACTS, native=POWER_NATIVE_CONTRACT,
        services=('turn_on', 'turn_off'), provider_name='upstream_typed_power'),
    'fan': SimpleNamespace(
        provider=FanProvider, refusal=FanRefusal, service=FanService, core=FanCoreAuthority,
        operations=FAN_OPERATIONS, tool=control_fan, request=FanRequest, entity='fan.synthetic',
        action='turn_off', initial='on', binding='ordinary_fan_binding', outcome='fan_outcome',
        releases=FAN_RELEASES, semantic=FAN_SEMANTIC_CONTRACTS, native=FAN_NATIVE_CONTRACT,
        services=('turn_on', 'turn_off', 'set_percentage'), provider_name='upstream_typed_fan'),
    'helper': SimpleNamespace(
        provider=HelperProvider, refusal=HelperRefusal, service=HelperService, core=HelperCoreAuthority,
        operations=HELPER_VALUE_OPERATIONS, tool=control_helper, request=HelperRequest,
        entity='input_boolean.synthetic', action='turn_on', initial='off',
        binding='ordinary_helper_value_binding', outcome='helper_value_outcome',
        releases=HELPER_RELEASES, semantic=HELPER_SEMANTIC_CONTRACTS, native=HELPER_NATIVE_CONTRACT,
        services=('turn_on', 'turn_off'),
        provider_name='upstream_typed_helper_value'),
}
# Section 8.1 item 3: every key the typed wrappers must never forward.
FORBIDDEN_ARGUMENTS = (
    {'ws_command': 'config/entity_registry/list'}, {'result_fields': ['entity_id']},
    {'result_attribute_keys': ['brightness']}, {'wait': True}, {'return_response': True},
    {'verbose': True}, {'data': {}}, {'domain': 'lock'}, {'service': 'unlock'},
    {'synthetic_unknown_key': 1},
)


def extra_targets(kind):
    entity = FAMILIES[kind].entity
    domain = entity.split('.')[0]
    # 9.2.0 ha_call_service accepts comma-separated entity_id lists.
    return ({'entity_id': f'{entity},{domain}.other'}, {'entity_id': [entity, f'{domain}.other']},
            {'entity_id': f'{entity} {domain}.other'})


class Clock:
    """Fake wall clock; the inline observation poll sleeps on it."""
    def __init__(self):
        self.value = NOW

    def __call__(self):
        return self.value

    async def sleep(self, seconds):
        self.value += timedelta(seconds=seconds)
        await asyncio.sleep(0)


class Home(FakeHomeAssistant):
    """One synthetic Home Assistant holding the reviewed target of one family."""

    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        family = FAMILIES[kind]
        if kind == 'power':
            self.add_switch(family.entity, family.initial)
        elif kind == 'fan':
            self.add_fan(family.entity, family.initial, 50)
        else:
            self.add_helper(family.entity, family.initial)

    @property
    def state(self):
        return self.states[FAMILIES[self.kind].entity]['state']

    @property
    def percentage(self):
        return self.states[FAMILIES[self.kind].entity]['attributes'].get('percentage')

    def writes_sent(self):
        return [payload for payload in self.sent]

    def last_op(self):
        return self.calls[-1][0] if self.calls else None


class Harness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = Clock()
        self.telemetry, token = begin_request('synthetic-HAMCP-319-typed')
        self.addCleanup(end_request, token)
        signer = CoreSigner()  # ephemeral test key; no production signing material
        entries = [core_entry(v, typed_operations=True) for v in ('2026.10.0', '2026.10.1')]
        for entry in entries:
            entry['image_index_digest'] = 'sha256:' + sha256(('synthetic-' + entry['version']).encode()).hexdigest()
        raw = signer.journal_raw(entries=entries)
        async def fetch(*args):
            return raw
        self.registry = CoreReleaseRegistry(enabled=True, public_key=signer.public_key_base64,
                                            cache_path=self.root / 'registry.json', fetcher=fetch,
                                            now=lambda: NOW)
        self.core = CoreRuntime()
        self.source = ProjectedCoreSource(self.registry, '2026.10.1', typed_operations=True)
        self.core.configure(object(), source=self.source, release_registry=self.registry)
        await self.core.reconcile_once('startup')

    def operation(self, kind, *, action=None, core=None):
        family = FAMILIES[kind]
        self.clock.value = NOW  # each subtest starts inside its authorization window
        home = Home(kind)
        provider = home.provider(family.provider)
        kwargs = dict(now=self.clock, sleep=self.clock.sleep)
        if kind == 'helper':
            async def reader(entity_id):
                return deepcopy(OPAQUE_ONLY)
            kwargs['dependency_reader'] = reader
        service = family.service(self.root / uuid.uuid4().hex, provider, family.core(core or self.core), **kwargs)
        self.addAsyncCleanup(service.close)
        request = self.request(kind, action=action)
        return home, service, request

    def request(self, kind, *, action=None, operation_id=None):
        family = FAMILIES[kind]
        request = family.request(entity_id=family.entity, action=action or family.action,
                                 operation_id=operation_id or f'{int(NOW.timestamp())}-{uuid.uuid4().hex}')
        setattr(self.telemetry, family.binding, digest(request.model_dump()))
        return request

    async def public_call(self, home, service, request):
        family = FAMILIES[home.kind]
        with patch.object(family.operations, 'service', service):
            return json.loads(await family.tool(**request.model_dump(exclude_none=True)))

    async def read_task(self, home, service, task_id):
        with patch.object(FAMILIES[home.kind].operations, 'service', service):
            return json.loads(await get_execution_task(task_id))

    @staticmethod
    def outcome(service, task_id):
        """The executor's normalized outcome for the durable record."""
        return SharedOperationExecutor._result(service.executions.get(task_id)).outcome

    async def wait_for(self, predicate, pending=None):
        async with asyncio.timeout(10):
            while not predicate():
                if pending is not None and pending.done():
                    break
                await asyncio.sleep(0.01)

    async def settle(self, service):
        await asyncio.gather(*list(service.active.values()), return_exceptions=True)

    # Shared assertions ---------------------------------------------------------

    def assert_verified(self, result, home, service, request, version=None):
        family = FAMILIES[home.kind]
        data = result.get('data', {})
        self.assertTrue(result['success'], result)
        self.assertEqual(data.get('state'), 'succeeded_verified', result)
        if home.kind == 'helper':
            self.assertEqual(data['status'], 'succeeded_verified')
        self.assertEqual(data['provider'], family.provider_name)
        self.assertEqual(data['provider_contract'], family.native)
        self.assertEqual(data['core_binding']['version'], '2026.10.1')
        self.assertEqual(data['provider_attempt_count'], 1)
        self.assertTrue(data['dispatch_intent_recorded'])
        self.assertEqual(result['metadata']['task_id'], request.task_id)
        self.assertEqual(home.writes, 1)
        self.assertEqual(home.sent, [self.closed_payload(request)])
        self.assertEqual(service.locks.records(), ())

    @staticmethod
    def closed_payload(request):
        arguments = request.arguments()
        payload = {'type': 'call_service', 'domain': arguments['domain'], 'service': arguments['service'],
                   'target': {'entity_id': arguments['entity_id']}}
        if arguments['data']:
            payload['service_data'] = dict(arguments['data'])
        return payload

    def assert_uncertain(self, home, service, request, *, response_received=False):
        """Post-intent uncertainty per the section 6.2 matrix.

        Send or reply loss (no provider response) is ``dispatch_indeterminate``
        for power and fan; once a response was recorded, an interrupted
        observation keeps the existing uncertain ``observing`` outcome (matrix
        row "Observation timeout"). Helper reports ``changed_unverified``.
        """
        receipt = service.receipt(request.task_id)
        self.assertIsNotNone(receipt)
        self.assertTrue(receipt['dispatch_intent_recorded'], receipt)
        self.assertIs(receipt['provider_response_received'], response_received, receipt)
        self.assertFalse(receipt['terminal'], receipt)
        self.assertIsNone(receipt['terminal_outcome'])
        self.assertIs(receipt['provider_dispatch_occurred'], True, receipt)
        self.assertTrue(receipt['redispatch_prohibited'], receipt)
        self.assertLessEqual(home.writes, 1)
        outcome = self.outcome(service, request.task_id)
        self.assertEqual(outcome, 'observing' if response_received else 'dispatch_indeterminate')
        if home.kind == 'helper':
            self.assertEqual(status_of(receipt), 'changed_unverified', receipt)
        return receipt


class TypedWritePositives(Harness):
    """Plan -> apply -> verified readback, exact closed payload, on the native Core provider."""

    async def positive(self, kind):
        family = FAMILIES[kind]
        home, service, request = self.operation(kind)
        result = await self.public_call(home, service, request)
        self.assert_verified(result, home, service, request)
        # Rule 6: the exact constructed key/value set, one closed payload.
        domain = family.entity.split('.')[0]
        self.assertEqual(home.sent, [{'type': 'call_service', 'domain': domain, 'service': request.action,
                                      'target': {'entity_id': family.entity}}])
        called = [name for name, _ in home.calls]
        self.assertTrue(set(called) <= {'get_state', 'get_services', 'call_service'}, called)
        self.assertEqual(called.count('call_service'), 1)
        # The write is followed by the exact readback and nothing else.
        self.assertEqual(called[-1], 'get_state')
        self.assertLess(called.index('call_service'), len(called) - 1)
        # Same ID only reconciles; no second write.
        replay = await self.public_call(home, service, request)
        self.assertEqual(replay['data']['state'], 'succeeded_verified')
        read = await self.read_task(home, service, request.task_id)
        self.assertEqual(read['data']['state'], 'succeeded_verified', read)
        self.assertEqual(home.writes, 1)

    async def test_native_power_positive(self):
        await self.positive('power')

    async def test_native_fan_positive(self):
        await self.positive('fan')

    async def test_native_helper_positive(self):
        await self.positive('helper')

    async def test_fan_percentage_exact_arguments(self):
        home, service, _ = self.operation('fan')
        request = FanRequest(entity_id='fan.synthetic', action='set_percentage', percentage=30,
                             operation_id=f'{int(NOW.timestamp())}-{uuid.uuid4().hex}')
        self.telemetry.ordinary_fan_binding = digest(request.model_dump())
        result = await self.public_call(home, service, request)
        self.assertEqual(result.get('data', {}).get('state'), 'succeeded_verified', result)
        self.assertEqual(home.sent, [{'type': 'call_service', 'domain': 'fan', 'service': 'set_percentage',
                                      'target': {'entity_id': 'fan.synthetic'},
                                      'service_data': {'percentage': 30}}])
        self.assertEqual((home.state, home.percentage), ('on', 30))

    def test_legacy_release_rows_stay_exact_and_the_native_contract_is_separate(self):
        registry = load_reviewed_upstream_release_registry()
        for kind, family in FAMILIES.items():
            for version in VERSIONS:
                with self.subTest(kind=kind, version=version):
                    release = registry.by_version[version]
                    self.assertEqual(family.releases[version][:2], (release.entry_id, release.source_commit))
                    self.assertEqual(family.semantic[version], f'ha-mcp-{version}-single-' +
                                     {'power': 'power-v2', 'fan': 'fan-v2', 'helper': 'helper-value-v1'}[kind])
                    # The native contract is a new string; it is not any legacy row.
                    self.assertNotIn(family.native, [row[2] for row in family.releases.values()])
                    self.assertNotIn(family.native, family.semantic.values())
            # An adjacent unreviewed version has no row.
            for version in UNREVIEWED:
                with self.subTest(kind=kind, version=version):
                    self.assertNotIn(version, family.releases)
        self.assertEqual(FAN_RELEASES['9.2.0'][2], 'core-2026.9.2-ha-mcp-9.2.0-single-fan-v1')
        self.assertEqual(POWER_RELEASES['9.2.0'][2], 'core-2026.9.2-ha-mcp-9.2.0-single-power-v1')
        self.assertEqual(HELPER_RELEASES['9.2.0'][:2],
                         ('ha-mcp-v9.2.0-9de5bf6c', '51e3aac788482a081807591cd5d58d07dc4e540b'))
        self.assertEqual((FAN_NATIVE_CONTRACT, POWER_NATIVE_CONTRACT, HELPER_NATIVE_CONTRACT),
                         ('core-native-single-fan-v1', 'core-native-single-power-v1',
                          'core-native-single-helper-value-v1'))

    async def test_a_legacy_contract_is_readable_for_recovery_but_never_prepared_or_dispatched(self):
        # Replaces the exact-catalog and cross-release mapping test: there is no
        # catalog any more; the surviving rule is "a shipped ha-mcp contract is
        # read-only, an unknown one is refused, nothing else maps".
        for kind, family in FAMILIES.items():
            legacy = [row[2] for row in family.releases.values()] + list(family.semantic.values())
            unknown = [family.semantic['9.2.0'].replace('9.2.0', version) for version in UNREVIEWED]
            for contract in legacy:
                with self.subTest(kind=kind, contract=contract):
                    home, service, request = self.operation(kind)
                    provider = service.provider
                    with self.assertRaisesRegex(family.refusal, 'contract_retired'):
                        await provider.services(request, lambda: None, contract=contract)
                    with self.assertRaisesRegex(family.refusal, 'contract_retired'):
                        await provider.dispatch(request, lambda: None, contract=contract)
                    self.assertEqual(home.calls, [])
                    self.assertEqual(home.writes, 0)
                    state = await provider.state(family.entity, lambda: None, contract=contract)
                    self.assertEqual(state['entity_id'], family.entity)
                    self.assertEqual([name for name, _ in home.calls], ['get_state'])
            for contract in unknown:
                with self.subTest(kind=kind, contract=contract):
                    home, service, request = self.operation(kind)
                    with self.assertRaisesRegex(family.refusal, 'contract_unknown'):
                        await service.provider.services(request, lambda: None, contract=contract)
                    with self.assertRaisesRegex(family.refusal, 'contract_unknown'):
                        await service.provider.state(family.entity, lambda: None, contract=contract)
                    self.assertEqual(home.calls, [])
                    self.assertEqual(home.writes, 0)


class ForwardingRefusals(Harness):
    """Section 8.1 item 3: refused before dispatch, zero Core calls."""

    def test_request_models_reject_every_forbidden_key_and_extra_target(self):
        for kind, family in FAMILIES.items():
            base = {'entity_id': family.entity, 'action': family.action,
                    'operation_id': f'{int(NOW.timestamp())}-{uuid.uuid4().hex}'}
            for change in FORBIDDEN_ARGUMENTS + extra_targets(kind):
                with self.subTest(kind=kind, change=change):
                    with self.assertRaises(ValidationError):
                        family.request.model_validate({**base, **change})

    async def test_provider_revalidation_refuses_constructed_requests_with_zero_core_calls(self):
        for kind, family in FAMILIES.items():
            home, service, request = self.operation(kind)
            for change in FORBIDDEN_ARGUMENTS + extra_targets(kind):
                smuggled = SimpleNamespace(task_id=request.task_id, operation_id=request.operation_id,
                                           model_dump=lambda change=change: {**request.model_dump(), **change})
                with self.subTest(kind=kind, change=change):
                    with self.assertRaises(ValidationError):
                        await service.provider.dispatch(smuggled, lambda: None)
                    with self.assertRaises(ValidationError):
                        await service.provider.services(smuggled, lambda: None)
                    with self.assertRaises((ValidationError, family.refusal)):
                        await service.control(smuggled)
            self.assertEqual(home.calls, [])
            self.assertEqual(home.writes, 0)
            self.assertIsNone(service.load(request.task_id))

    async def test_public_tool_rejects_forbidden_keys_before_any_core_contact(self):
        for kind, family in FAMILIES.items():
            home, service, request = self.operation(kind)
            for change in FORBIDDEN_ARGUMENTS + extra_targets(kind):
                with self.subTest(kind=kind, change=change), \
                     patch.object(family.operations, 'service', service):
                    try:
                        raw = await family.tool(**{**request.model_dump(exclude_none=True), **change})
                    except (TypeError, ValidationError):
                        continue  # rejected by the Python signature itself
                    self.assertFalse(json.loads(raw)['success'], raw)
            self.assertEqual(home.calls, [])
            self.assertEqual(home.writes, 0)


class GatewayForwardingRefusals(unittest.TestCase):
    """Strict routing validation: HTTP 400 before the tool runs, zero contact."""

    def run_gateway(self, kind):
        from tests.test_mcp_inbound_security import settings_for, SECRET as GATEWAY_SECRET
        from tests.same_thread_asgi_client import SameThreadAsgiTestClient
        from ha_mcp_engineering.mcp_server import create_mcp_server
        from ha_mcp_engineering.routing import AuthenticatedMcpGateway
        from ha_mcp_engineering.audit import AuditLogger
        family = FAMILIES[kind]
        with tempfile.TemporaryDirectory() as directory:
            settings = settings_for(directory)
            clock, core, home = Clock(), SignedCore(), Home(kind)
            audit = AuditLogger(settings.audit_path, 'synthetic-audit-secret')
            kwargs = dict(now=clock, sleep=clock.sleep, audit=audit)
            if kind == 'helper':
                async def reader(entity_id):
                    return deepcopy(OPAQUE_ONLY)
                kwargs['dependency_reader'] = reader
            service = family.service(directory, home.provider(family.provider), family.core(core), **kwargs)
            server = create_mcp_server(settings); server.tool()(family.tool)
            inner = server.streamable_http_app()
            gateway = AuthenticatedMcpGateway(inner, settings, audit)
            name = family.tool.__name__
            def body(**change):
                arguments = dict(entity_id=family.entity, action=family.action,
                                 operation_id=f'{int(clock().timestamp())}-{uuid.uuid4().hex}')
                arguments.update(change)
                return {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                        'params': {'name': name, 'arguments': arguments}}
            headers = {'accept': 'application/json, text/event-stream'}
            path = '/' + GATEWAY_SECRET + '/mcp'
            with patch.object(family.operations, 'service', service), SameThreadAsgiTestClient(
                    gateway, lifespan_app=inner, base_url='http://127.0.0.1:8100') as client:
                for change in FORBIDDEN_ARGUMENTS + extra_targets(kind):
                    with self.subTest(kind=kind, change=change):
                        self.assertEqual(client.post(path, json=body(**change), headers=headers).status_code,
                                         400, change)
                self.assertEqual(home.calls, [])
                self.assertEqual(home.writes, 0)
                response = client.post(path, json=body(), headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertIn('succeeded_verified', response.text)
            self.assertEqual(home.writes, 1)
            expected = family.request(entity_id=family.entity, action=family.action,
                                      operation_id=f'{int(NOW.timestamp())}-{"0" * 32}')
            self.assertEqual(home.sent, [Harness.closed_payload(expected)])

    def test_power_gateway_refuses_forwarding_keys(self):
        self.run_gateway('power')

    def test_fan_gateway_refuses_forwarding_keys(self):
        self.run_gateway('fan')

    def test_helper_gateway_refuses_forwarding_keys(self):
        self.run_gateway('helper')


class CancellationMatrix(Harness):
    """Section 8.1 item 5 at five injection points with real task cancellation."""

    async def cancel_execution(self, home, service, request, reached):
        """Run the public call until ``reached``, then cancel the execution task."""
        pending = asyncio.create_task(self.public_call(home, service, request))
        await self.wait_for(lambda: reached() and request.task_id in service.active, pending)
        self.assertFalse(pending.done())
        service.active[request.task_id].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        await self.settle(service)
        self.assertNotIn(request.task_id, service.active)

    async def recover(self, home, service, request, *, applied):
        """Status and recovery reconcile from durable state; never redispatch."""
        home.hooks.clear(); home.before = None
        writes = home.writes
        # While the cancelled owner's claim is unexpired, status reports only.
        early = await self.read_task(home, service, request.task_id)
        data = early['data']
        self.assertEqual(data['task_id'], request.task_id, early)
        self.assertTrue(data['dispatch_intent_recorded'], early)
        self.assertTrue(data['redispatch_prohibited'], early)
        self.assertIs(data['provider_dispatch_occurred'], True, early)
        not_before = data.get('observation_status', {}).get('next_reobservation_not_before')
        if not data['terminal'] and not_before:
            # Read-only recovery after the claim and lease expire.
            self.clock.value = datetime.fromisoformat(not_before) + timedelta(seconds=1)
            # HAMCP-379 design ruling 2: get_execution_task is a pure read, so
            # a read before the sweep leaves the task as it was; the 30 s
            # sweep (recover_once) does the recovery.
            record = service.executions.get(request.task_id)
            await self.read_task(home, service, request.task_id)
            self.assertEqual(service.executions.get(request.task_id), record)
            await service.recover_once()
        read = await self.read_task(home, service, request.task_id)
        replay = await self.public_call(home, service, request)
        self.assertEqual(replay['metadata']['task_id'], request.task_id, replay)
        if applied:
            self.assertEqual(read['data']['state'], 'succeeded_verified', read)
        else:
            self.assertNotEqual(read['data']['state'], 'succeeded_verified', read)
            if not read['data']['terminal'] and home.kind == 'helper':
                self.assertEqual(read['data']['status'], 'changed_unverified', read)
            # Past the evidence deadline the final read still cannot claim
            # success, a confirmed non-send, or a pre-dispatch failure.
            self.clock.value = datetime.fromisoformat(read['data']['observation_status']['evidence_deadline']) \
                + timedelta(seconds=1)
            await service.recover_once()
            read = await self.read_task(home, service, request.task_id)
            data = read['data']
            self.assertNotEqual(data['state'], 'succeeded_verified', read)
            self.assertNotIn(data['terminal_outcome'], ('succeeded_verified', 'dispatch_failed_confirmed',
                                                        'failed_pre_dispatch'), read)
            self.assertIs(data['provider_dispatch_occurred'], True, read)
            # The existing uncertain terminal: held for review, never retried.
            self.assertEqual((data['state'], data['terminal_outcome']),
                             ('manual_review_required', 'manual_review_required'), read)
            if home.kind == 'helper':
                self.assertEqual(data['status'], 'changed_unverified', read)
        self.assertEqual(home.writes, writes)
        self.assertLessEqual(len(home.sent), 1)
        return read

    async def test_point_1_before_intent_cancellation_leaves_no_task(self):
        for kind in FAMILIES:
            with self.subTest(kind=kind):
                self.telemetry.audit_context.clear()
                home, service, request = self.operation(kind)
                async def hang():
                    await asyncio.Event().wait()
                home.at('get_services', 1, hang)
                pending = asyncio.create_task(self.public_call(home, service, request))
                await self.wait_for(lambda: ('get_services' in [name for name, _ in home.calls]), pending)
                self.assertFalse(pending.done())
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertIsNone(service.load(request.task_id))
                self.assertIsNone(service.executions.get(request.task_id))
                self.assertEqual(home.sent, [])
                self.assertEqual(home.writes, 0)
                self.assertEqual(service.locks.records(), ())
                self.assertEqual(self.telemetry.audit_context[FAMILIES[kind].outcome],
                                 'preparation_failed_no_task')

    async def test_point_2a_proven_pre_send_refusal_stays_call_not_sent(self):
        # Two proofs of "not sent": the Core authority retires after the intent
        # and before the send (the executor never reaches the provider's send),
        # and the WebSocket client proves the frame was never written.
        for kind in FAMILIES:
            for proof in ('authority_retired', 'client_proof'):
                with self.subTest(kind=kind, proof=proof):
                    signed = SignedCore()
                    home, service, request = self.operation(kind, core=signed)
                    if proof == 'authority_retired':
                        commit = service.executions.commit_dispatch_intent
                        def retire_after_intent(*args, **kwargs):
                            value = commit(*args, **kwargs)
                            signed.allowed = False  # revalidation after the callback
                            return value
                        patcher = patch.object(service.executions, 'commit_dispatch_intent',
                                               retire_after_intent)
                    else:
                        home.mode = 'not_sent'
                        patcher = patch.object(service, 'now', service.now)  # no-op context
                    with patcher:
                        result = await self.public_call(home, service, request)
                    if proof == 'authority_retired':
                        self.assertEqual(home.sent, [])
                        self.assertEqual(home.writes, 0)
                    else:
                        # The fake counts the attempted frame; the client proved it unwritten.
                        self.assertEqual(home.writes, 1)
                    receipt = service.receipt(request.task_id)
                    self.assertTrue(receipt['dispatch_intent_recorded'], receipt)
                    self.assertTrue(receipt['terminal'], receipt)
                    self.assertEqual(receipt['terminal_outcome'], 'dispatch_failed_confirmed', receipt)
                    self.assertIs(receipt['provider_dispatch_occurred'], False, receipt)
                    self.assertNotEqual(self.outcome(service, request.task_id), 'dispatch_indeterminate')
                    if kind == 'helper':
                        self.assertEqual(status_of(receipt), 'provider_unavailable')
                    self.assertEqual(result['metadata']['task_id'], request.task_id)
                    signed.allowed = True
                    home.mode = 'success'
                    attempted = home.writes
                    read = await self.read_task(home, service, request.task_id)
                    self.assertEqual(read['data']['terminal_outcome'], 'dispatch_failed_confirmed', read)
                    await self.public_call(home, service, request)
                    self.assertEqual(home.writes, attempted)  # a confirmed not-sent is never retried

    async def test_point_2b_cancellation_after_intent_before_send_is_indeterminate(self):
        for kind in FAMILIES:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                # The provider sends with no suspension after the intent callback,
                # so the cancellation is delivered at the exact send boundary
                # (the call that precedes the frame), not at a later await.
                def cancelled_at_send_boundary():
                    raise asyncio.CancelledError()
                with patch('ha_mcp_engineering.providers.native_control.mark_provider_send',
                           cancelled_at_send_boundary):
                    with self.assertRaises(asyncio.CancelledError):
                        await self.public_call(home, service, request)
                    await self.settle(service)
                self.assertEqual(home.sent, [])
                self.assert_uncertain(home, service, request)
                await self.recover(home, service, request, applied=False)

    async def test_point_3_cancellation_during_send_is_indeterminate(self):
        for kind in FAMILIES:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                async def hold():
                    await asyncio.Event().wait()
                home.at('call_service', 1, hold)  # the frame is in flight, never applied
                await self.cancel_execution(home, service, request,
                                            lambda: any(name == 'call_service' for name, _ in home.calls))
                self.assertEqual(home.writes, 0)
                self.assert_uncertain(home, service, request)
                await self.recover(home, service, request, applied=False)

    async def test_point_4_application_before_reply_is_indeterminate_then_verifies(self):
        for kind in FAMILIES:
            with self.subTest(kind=kind, injection='cancel'):
                home, service, request = self.operation(kind)
                send = home.ws.command
                async def apply_then_hang(payload):
                    result = await send(payload)  # the effect lands in Core
                    if payload['type'] == 'call_service':
                        await asyncio.Event().wait()  # the reply never arrives
                    return result
                home.ws.command = apply_then_hang
                await self.cancel_execution(home, service, request, lambda: home.writes == 1)
                self.assert_uncertain(home, service, request)
                home.ws.command = send
                await self.recover(home, service, request, applied=True)
                self.assertEqual(home.writes, 1)
            for mode in ('timeout', 'lost'):
                with self.subTest(kind=kind, injection=mode):
                    home, service, request = self.operation(kind)
                    home.mode = mode  # applied, then the reply is lost
                    result = await self.public_call(home, service, request)
                    self.assertEqual(home.writes, 1)
                    self.assertTrue(result['success'], result)
                    self.assertTrue(result['data']['dispatch_intent_recorded'])
                    self.assertFalse(result['data']['provider_response_received'])
                    self.assertNotEqual(result['data'].get('provider_dispatch_occurred'), False)
                    home.mode = 'success'
                    await self.recover(home, service, request, applied=True)

    async def test_point_5_cancellation_during_observation_stays_uncertain_then_verifies(self):
        for kind in FAMILIES:
            with self.subTest(kind=kind):
                home, service, request = self.operation(kind)
                async def hang_after_write(operation):
                    if home.writes and operation == 'get_state':
                        await asyncio.Event().wait()
                home.before = hang_after_write
                await self.cancel_execution(
                    home, service, request, lambda: home.writes == 1 and home.last_op() == 'get_state')
                self.assertEqual(home.writes, 1)
                self.assert_uncertain(home, service, request, response_received=True)
                await self.recover(home, service, request, applied=True)
                self.assertEqual(home.writes, 1)

    async def test_lost_reply_goes_to_observation(self):
        # Was the partial-timeout envelope: a call that ends in a timeout is
        # decided by the readback, never by the reply.
        for kind in FAMILIES:
            with self.subTest(kind=kind, effect=True):
                home, service, request = self.operation(kind)
                home.mode = 'timeout'
                result = await self.public_call(home, service, request)
                self.assert_verified(result, home, service, request)
            with self.subTest(kind=kind, effect=False):
                home, service, request = self.operation(kind)
                home.mode = 'timeout'
                home.effect = lambda payload, state: None  # Core timed out and changed nothing
                await self.public_call(home, service, request)
                self.assertEqual(home.writes, 1)
                receipt = service.receipt(request.task_id)
                self.assertFalse(receipt['terminal'], receipt)
                self.assertFalse(receipt['provider_response_received'])
                if kind == 'helper':
                    self.assertEqual(status_of(receipt), 'changed_unverified')


class AcceptedReplyReadbackDecides(Harness):
    """Section 8.1 item 6: an empty accepted reply never means not sent or failure."""

    async def test_empty_accepted_reply_goes_to_observation(self):
        for kind in FAMILIES:
            with self.subTest(kind=kind, readback='matching'):
                home, service, request = self.operation(kind)
                result = await self.public_call(home, service, request)  # Core replies with an empty result
                self.assert_verified(result, home, service, request)
                self.assertTrue(result['data']['provider_response_received'])
            with self.subTest(kind=kind, readback='non_matching'):
                home, service, request = self.operation(kind)
                home.mode = 'ack_only'  # accepted, nothing changed
                result = await self.public_call(home, service, request)
                self.assertTrue(result['success'], result)
                data = result['data']
                self.assertEqual(home.writes, 1)
                self.assertTrue(data['dispatch_intent_recorded'])
                self.assertTrue(data['provider_response_received'])
                self.assertFalse(data['terminal'], data)
                self.assertNotEqual(data['state'], 'succeeded_verified')
                self.assertNotEqual(data.get('provider_dispatch_occurred'), False, data)
                self.assertNotIn(data.get('terminal_outcome'), ('dispatch_failed_confirmed',
                                                                 'failed_pre_dispatch'))
                if kind == 'helper':
                    self.assertEqual(data['status'], 'changed_unverified', data)
                read = await self.read_task(home, service, request.task_id)
                self.assertNotEqual(read['data']['state'], 'succeeded_verified', read)
                self.assertEqual(home.writes, 1)


if __name__ == '__main__':
    unittest.main()
