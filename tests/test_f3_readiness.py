"""F3 request admission: real Linux stores, synthetic writers, no live peers."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import ExitStack
import importlib
import json
import sys
import unittest
from unittest.mock import patch

from tests import test_f3_orphan_child_recovery as history_fixtures
from tests import test_beta24_pre_rc_hardening as gateway_fixtures
from ha_mcp_engineering import application
from ha_mcp_engineering import bulk_executor
from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from tests.test_beta_observability import preserve_create_application_state
from tests.test_catalog_readiness import application_gateway
from support import loop_turns


# HAMCP-784: every package module that records a LINE event while the
# readiness and MCP admission routes below run (measured over all loaded
# ``ha_mcp_engineering`` modules). The whole-package comparison keeps this
# list honest: history-proportional work anywhere else fails there.
READINESS_MODULES = (
    'ha_mcp_engineering.application',
    'ha_mcp_engineering.f3_runtime.runtime',
    'ha_mcp_engineering.inbound_security',
    'ha_mcp_engineering.logging_config',
    'ha_mcp_engineering.observability',
    'ha_mcp_engineering.request_context',
    'ha_mcp_engineering.routing',
    'ha_mcp_engineering.sanitization',
    'ha_mcp_engineering.secret_paths',
    'ha_mcp_engineering.secret_set',
)


def package_modules():
    return tuple(module for name, module in sorted(sys.modules.items())
                 if name.partition('.')[0] == 'ha_mcp_engineering'
                 and getattr(module, '__file__', None))


def loop_work(turns):
    """Package LINE events in total and in the busiest asyncio callback."""
    per_turn = Counter()
    for slots in turns.hits.values():
        for (turn, _frame), count in slots.items():
            per_turn[turn] += count
    return {'line_events': sum(per_turn.values()),
            'maximum_turn_line_events': max(per_turn.values(), default=0)}


class ReadinessHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # HAMCP-362: application_gateway() runs create_application() with
        # most singletons replaced, but the real TRACE_SNAPSHOTS, the
        # read-only inventory and analysis services and the root logger's SDK
        # filter are configured in place and outlived this module. No later
        # test is known to fail on that residue; the restore keeps it so.
        preserve_create_application_state(self)
        self.fixture = history_fixtures.OrphanChildRecoveryTests()
        await self.fixture.asyncSetUp()
        self.runtime = self.fixture.runtime

    async def asyncTearDown(self):
        await self.fixture.asyncTearDown()

    async def test_routine_readiness_never_traverses_retained_history(self):
        # HAMCP-784: loop work is counted, not timed. At every history the
        # narrowed modules must record exactly the history-0 LINE events in
        # total and in the busiest callback; retained history may not add
        # loop work that the zero operation counts below do not see. At
        # histories 0 and 1,023 the same comparison runs once over every
        # loaded package module (serial, reconciled), so history-proportional
        # work outside READINESS_MODULES fails as well.
        modules = tuple(importlib.import_module(name) for name in READINESS_MODULES)
        baseline, package = {}, {}
        for count in (0, 12, 200, 1023):
            self.fixture._populate_terminal_history(task_count=count, declarations_per_task=1)
            if count in (0, 1023):
                with self.subTest(history=count, modules='package'):
                    gateway, app = application_gateway(self.runtime, reconciled=True)
                    observation, counts, worker = await self._observe(
                        gateway, package_modules(), concurrent=False)
                    self.assertEqual(counts, {name: 0 for name in counts})
                    worker.assert_not_called()
                    self.assertEqual(observation['http_statuses'], [200])
                    self.assertEqual(app.calls, 20)
                    package[count] = observation['loop_work']
                    print(json.dumps({'phase': 'package_readiness', 'history': count,
                                      'loop_work': package[count]}), flush=True)
                    self.assertEqual(package[count], package[0])
            with self.subTest(history=count, modules='readiness'):
                for reconciled in (True, False):
                    gateway, app = application_gateway(self.runtime, reconciled=reconciled)
                    for concurrent in (False, True):
                        observation, counts, worker = await self._observe(
                            gateway, modules, concurrent=concurrent)
                        print(json.dumps({
                            'phase': 'routine_readiness', 'history': count,
                            'catalog_reconciled': reconciled, 'concurrent': concurrent,
                            'operations': counts, **observation,
                        }), flush=True)
                        self.assertEqual(counts, {name: 0 for name in counts})
                        worker.assert_not_called()
                        self.assertEqual(set(observation['http_statuses']), {200 if reconciled else 503})
                        expected = baseline.setdefault((reconciled, concurrent), observation['loop_work'])
                        self.assertEqual(observation['loop_work'], expected)
                    self.assertEqual(app.calls, 40 if reconciled else 0)
                self.assertFalse(any(call[0] == 'write' for call in self.fixture.gateway.calls))

    async def _observe(self, gateway, modules, *, concurrent):
        with ExitStack() as stack:
            stack.enter_context(patch.object(application, 'GOVERNANCE', gateway._test_governance))
            counts = {}
            for name in ('list', 'all_declarations', 'manifest_for_task', '_raw_envelope'):
                counts[name] = stack.enter_context(patch.object(
                    self.runtime.children, name, wraps=getattr(self.runtime.children, name)))
            counts['public_history'] = stack.enter_context(patch.object(
                self.fixture.service.task_repository, 'list',
                wraps=self.fixture.service.task_repository.list))
            worker = stack.enter_context(patch('asyncio.to_thread', side_effect=AssertionError('readiness enqueued work')))
            # HAMCP-801: bulk work runs on its own pool, not to_thread.
            bulk = stack.enter_context(patch.object(
                bulk_executor.BULK_EXECUTOR, 'run',
                side_effect=AssertionError('readiness enqueued bulk work')))
            observation = await self._measure_requests(gateway, modules, concurrent=concurrent)
            bulk.assert_not_called()
        return observation, {name: call.call_count for name, call in counts.items()}, worker

    async def _measure_requests(self, gateway, modules, *, concurrent):
        async def one(index):
            gateway.catalog_readiness_state()
            status, _ = await gateway_fixtures.CatalogReadinessBarrierTests.request(
                gateway, '/ready' if index % 2 else f'/{gateway_fixtures.SECRET}/mcp')
            await asyncio.sleep(0)
            return status
        with loop_turns.SleepGuard() as guard, loop_turns.LoopTurns(*modules) as turns:
            if concurrent:
                statuses = await asyncio.gather(*(one(i) for i in range(40)))
            else:
                statuses = [await one(i) for i in range(40)]
        self.assertEqual(guard.calls, [])
        return {'http_statuses': sorted(set(statuses)), 'loop_work': loop_work(turns)}


def tearDownModule():
    # HAMCP-288: create_application installs the process-wide secret-path
    # redaction; reset it so this module's synthetic upstream URL does not
    # redact another module's data in the same test process.
    _hamcp288_secret_paths.reset()
    # HAMCP-726: and the process-wide known-secret set it installs.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == '__main__':
    unittest.main()
