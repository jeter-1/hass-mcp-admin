"""HAMCP-937: a read error on the only stored plan that passes by itself.

A plan whose content was read and refused is not looked for again while its
file stays the same. A plan that could not be read may be a good one: the
next look has to try it again, or it stays hidden although nothing is wrong
with it.

Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import timedelta
import errno
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_beta11_restart_reconciliation as restarts  # noqa: E402
from tests import test_hamcp777_set_aside_records as records  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import storage  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
    ChangePlanStorageError,
)

SCANS = ("start", "list", "health")
PASSING = (errno.EIO, errno.EACCES)


@contextmanager
def unreadable(plan_id, error):
    """Every read of this plan's file fails; its folder and stamp are fine."""

    met = []
    with_evidence, plain = storage._read_record_text, Path.read_text

    def refuse(path):
        if path.stem == plan_id:
            met.append(path)
            raise error

    def read_with_evidence(path):
        refuse(path)
        return with_evidence(path)

    def read_plain(path, *args, **kwargs):
        refuse(path)
        return plain(path, *args, **kwargs)

    with (
        patch.object(storage, "_read_record_text", read_with_evidence),
        patch.object(Path, "read_text", read_plain),
    ):
        yield met


class OnlyPlanTests(unittest.IsolatedAsyncioTestCase):
    """The whole service, with one plan in the store."""

    _start = restarts.Beta11RestartReconciliationTests.asyncSetUp
    _stop = restarts.Beta11RestartReconciliationTests.asyncTearDown
    _grant = restarts.Beta11RestartReconciliationTests._grant
    _pending_addon_restart = (
        restarts.Beta11RestartReconciliationTests._pending_addon_restart
    )

    async def each(self):
        """A fresh store for each scan and each error."""

        for scan in SCANS:
            for number in PASSING:
                await self._start()
                try:
                    yield scan, number
                finally:
                    await self._stop()

    def again(self, plans=None):
        """The same store, met by a new service."""

        return ChangeGovernanceService(
            plans or ChangePlanRepository(self.root), restarts.LegacyGateway(),
            now=self.clock, lifecycle_gateway=self.gateway,
        )

    async def assert_health_fails(self, service):
        with self.assertRaises(GovernanceError) as failed:
            await service.async_health_summary()
        self.assertEqual(
            ErrorCode.CHANGE_PLAN_STORAGE_ERROR, failed.exception.code)

    async def one_bad_look(self, scan, number, plan_id):
        """The error meets one full scan. The reads after it are good."""

        with unreadable(plan_id, OSError(number, "made up")) as met:
            if scan == "start":
                plans = ChangePlanRepository(self.root)
            elif scan == "list":
                self.assertEqual([], self.service.repository.list())
            else:
                # What it answers meanwhile is a test of its own, below.
                with suppress(GovernanceError):
                    await self.service.async_health_summary()
        self.assertTrue(met)
        if scan != "start":
            plans = self.service.repository
        self.assertEqual({}, plans._entries)
        if scan == "start":
            self.service = self.again(plans)

    async def waiting(self):
        plan = (await self.service.create_addon_restart_plan(
            addon_slug="local_test_addon"))["plan"]
        self.service.approve(plan["plan_id"], plan["plan_hash"])
        return plan["plan_id"]

    async def test_a_waiting_plan_is_back_on_the_approval_page(self):
        async for scan, number in self.each():
            with self.subTest(scan=scan, error=errno.errorcode[number]):
                plan_id = await self.waiting()
                await self.one_bad_look(scan, number, plan_id)
                self.assertEqual(
                    [plan_id],
                    [row["plan_id"]
                     for row in self.service.pending_external_reviews()])

    async def test_a_new_plan_supersedes_the_one_that_was_not_read(self):
        async for scan, number in self.each():
            with self.subTest(scan=scan, error=errno.errorcode[number]):
                old = await self.waiting()
                await self.one_bad_look(scan, number, old)
                new = (await self.service.create_addon_restart_plan(
                    addon_slug="local_test_addon"))["plan"]["plan_id"]
                stored = self.service.repository
                self.assertEqual(
                    PlanStatus.SUPERSEDED,
                    stored.read_for_inspection(old).status)
                self.assertNotEqual(
                    PlanStatus.SUPERSEDED,
                    stored.read_for_inspection(new).status)

    async def test_a_sent_restart_without_a_task_record_finishes(self):
        async for scan, number in self.each():
            with self.subTest(scan=scan, error=errno.errorcode[number]):
                plan, task = await self._pending_addon_restart()
                (record,) = self.root.rglob(f"*{task.task_id}*.json")
                record.unlink()
                self.service = self.again()
                self.gateway.verification_status = "verified"
                await self.one_bad_look(scan, number, plan["plan_id"])
                self.clock.value += timedelta(seconds=45)
                await self.service.reconcile_execution_tasks(
                    trigger="periodic")
                await self.service.reconcile_operational_plans(
                    trigger="periodic")
                found = self.service.repository.read_for_inspection(
                    plan["plan_id"])
                self.assertEqual(
                    (PlanStatus.APPLIED, "applied_verified"),
                    (found.status, found.execution_outcome))

    async def test_health_fails_while_it_lasts_and_answers_after_it(self):
        for number in PASSING:
            await self._start()
            try:
                with self.subTest(error=errno.errorcode[number]):
                    plan_id = await self.waiting()
                    with unreadable(plan_id, OSError(number, "made up")):
                        for _ in range(3):
                            await self.assert_health_fails(self.service)
                    for _ in range(2):
                        health = await self.service.async_health_summary()
                        self.assertEqual(1, health["total_plans"])
                    self.assertEqual(
                        {plan_id}, set(self.service.repository._entries))
            finally:
                await self._stop()


class RememberedFilesTests(records.StoreCase):
    """Which refused files the next look leaves alone, for each full scan."""

    def setUp(self):
        super().setUp()
        self.only = self.plan()

    def after(self, scan):
        plans = ChangePlanRepository(self.root)
        if scan == "list":
            plans.list()
        elif scan == "health":
            records.health(plans)
        self.assertEqual({}, plans._entries)
        return plans

    def assert_remembered(self):
        for scan in SCANS:
            with self.subTest(scan=scan):
                plans = self.after(scan)
                self.assertEqual({self.plan_file(self.only)},
                                 set(plans._refused))
                self.assertTrue(plans.navigation_current())

    def test_a_file_that_names_another_plan(self):
        self.plan_file(self.only).write_bytes(
            records.plan_bytes(uuid.uuid4().hex))
        self.assert_remembered()

    def test_a_folder_in_its_place(self):
        self.plan_file(self.only).unlink()
        self.plan_file(self.only).mkdir()
        self.assert_remembered()

    def test_a_file_without_a_record_that_cannot_be_moved_away(self):
        for content in (b"{", b"[]", b"{}", b"\xff\xfe"):
            self.plan_file(self.only).write_bytes(content)
            with (
                self.subTest(content=content),
                patch.object(storage, "move_to_quarantine",
                             return_value="failed"),
            ):
                self.assert_remembered()

    def test_a_file_that_was_not_read(self):
        """Any other error, a kind nobody has thought of included."""

        for error in (
            *(OSError(number, "made up") for number in
              (*PASSING, errno.EMFILE, errno.ESTALE, errno.ELOOP)),
            OSError("without a number"),
            ChangePlanStorageError("of an unknown kind"),
        ):
            for scan in SCANS:
                with self.subTest(error=repr(error), scan=scan):
                    plans = ChangePlanRepository(self.root)
                    with unreadable(self.only, error) as met:
                        if scan == "start":
                            plans = ChangePlanRepository(self.root)
                        elif scan == "list":
                            self.assertEqual([], plans.list())
                        else:
                            self.assertEqual([], records.health(plans))
                    self.assertTrue(met)
                    self.assertEqual({}, plans._refused)
                    self.assertFalse(plans.navigation_current())
                    self.assertEqual(
                        (self.only,), plans.navigation_plan_ids(limit=10))


if __name__ == "__main__":
    unittest.main()
