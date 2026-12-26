"""HAMCP-880: a stop between "locked" and "lock tokens stored", contract 3.

A backup, a reload, a core restart and both add-on restarts then kept their
lock rows for good, although nothing had been sent: only contracts 1 and 2 were
given back. Contract 3 declares its lock set by key and mode, and its record
names the operation instead of the capability; the same proof now uses those.
"""

from __future__ import annotations

from datetime import timedelta
import hashlib
import json
import unittest
from unittest.mock import patch

from tests import test_f3_tokenless_lock_recovery as tokenless
from tests import test_hamcp797_timed_hold_each_operation as timed

from ha_mcp_engineering.f3.executor import SimulatedProcessLoss
from ha_mcp_engineering.f3.locks import LockOwnershipError
from ha_mcp_engineering.f3_configuration.locks import lock_set_hash
from ha_mcp_engineering.f3_runtime.repository import declared_record_operation


class _Stopped(timed._OneDay):
    async def given_back(self, service, plan, sends):
        runtime = self.running = service.f3_runtime
        with patch.object(
            type(runtime.children), "record_locks",
            side_effect=SimulatedProcessLoss("stop"),
        ), self.assertRaises(SimulatedProcessLoss):
            await service.apply(plan["plan_id"], plan["plan_hash"])
        rows = runtime.locks.records()
        self.assertTrue(rows)
        self.assertFalse(any(row.conflict_hold for row in rows))
        (declaration,) = runtime.children.all_declarations()
        self.assertEqual(3, declaration["plan_contract_version"])
        # Before the lock's own time has passed, nothing is given back.
        await runtime.recover_once("periodic")
        self.assertEqual(rows, runtime.locks.records())
        self.clock.advance(seconds=3 * 3600)
        await runtime.recover_once("startup")
        self.assertEqual((), runtime.locks.records())
        self.assertEqual({}, dict(runtime._readiness_faults))
        await self.after(timedelta(minutes=30))
        record = runtime.children.get(declaration["child_id"])
        self.assertTrue(record.terminal)
        self.assertIsNone(record.dispatch_intent)
        self.assertEqual(0, sends())


class LifecycleTests(_Stopped, timed.settlement._OperationalChild):
    async def check(self, create):
        await self.given_back(
            self.service, await self._grant(await create),
            lambda: self.lifecycle.dispatch_count)

    async def test_reload(self):
        await self.check(self.service.create_reload_plan(reload_target="automation"))

    async def test_addon_restart(self):
        await self.check(
            self.service.create_addon_restart_plan(addon_slug="local_test_addon"))

    async def test_core_restart(self):
        await self.check(self.service.create_home_assistant_restart_plan())


class BackupTests(_Stopped, timed._Backup):
    async def test_backup(self):
        await self.given_back(
            self.service,
            await self._grant(
                await self.service.create_backup_plan(backup_name="F3 disposable")),
            lambda: self.gateway.dispatch_count)


class SelfRestartTests(_Stopped, timed._Own):
    async def test_self_restart(self):
        service = await self.started(self.lifecycle())
        plan = await self.grant(
            service, await service.create_addon_restart_plan(addon_slug="self"))
        await self.given_back(service, plan, lambda: len(self.supervisor.posts))


class LockHashFormTests(unittest.TestCase):
    """Each contract accepts only the form of the hash that it declares."""

    setUp = tokenless.UnrecordedProofTests.setUp
    settle = tokenless.UnrecordedProofTests.settle

    def forms(self):
        short = [
            {"key": row.key, "mode": row.mode}
            for row in sorted(self.snapshot, key=lambda row: row.key.encode())
        ]
        return {
            "full": lock_set_hash(tokenless.requests(3)),
            "short": hashlib.sha256(json.dumps(
                short, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            ).encode()).hexdigest(),
        }

    def test_every_contract_with_every_form(self):
        for version in (0, 1, 2, 3, 4, None):
            for form, digest in self.forms().items():
                with self.subTest(contract=version, form=form):
                    self.setUp()
                    accepted = form == {1: "full", 2: "full", 3: "short"}.get(version)
                    if accepted:
                        self.assertEqual(3, self.settle(
                            plan_contract_version=version, complete_request_hash=digest))
                        self.assertEqual((), self.store.records())
                        continue
                    with self.assertRaises(LockOwnershipError):
                        self.settle(
                            plan_contract_version=version, complete_request_hash=digest)
                    self.assertEqual(self.snapshot, self.store.records())
                    self.assertEqual([], self.bound)

    def test_a_missing_row_is_refused_for_contract_3_too(self):
        with self.assertRaises(LockOwnershipError):
            self.settle(
                plan_contract_version=3, complete_request_hash=self.forms()["short"],
                expected_records=self.snapshot[:2])
        self.assertEqual(self.snapshot, self.store.records())


class RecordOperationTests(unittest.TestCase):
    def test_a_record_names_the_capability_or_the_operation(self):
        for version, expected in ((1, "cap"), (2, "cap"), (3, "op")):
            self.assertEqual(expected, declared_record_operation({
                "plan_contract_version": version,
                "capability_id": "cap", "operation_id": "op"}))


if __name__ == "__main__":
    unittest.main()
