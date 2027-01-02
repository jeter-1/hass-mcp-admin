"""HAMCP-829, 830 and 833: health and the plan list answer with a bad record.

One plan or task record that cannot be used was enough to take the health
answer and the whole plan list away. Now it is one named row, and every other
change is still shown. What the store itself cannot decide still fails.

Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_hamcp777_set_aside_steps as steps  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    MAX_HEALTH_DAMAGED_RECORDS,
    STORAGE_REFUSAL_NEXT_STEP,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanStorageError,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
)
from ha_mcp_engineering.handoff.provider import (  # noqa: E402
    EngineeringHandoffProvider,
)

PLAN_ERROR = ErrorCode.CHANGE_PLAN_STORAGE_ERROR.value
TASK_ERROR = ErrorCode.EXECUTION_TASK_STORAGE_ERROR.value
# The first list of a running server finds this damage while it reads its page.
MET_WHILE_READING = (
    ("plan", "corrupt", "before any read"), ("plan", "corrupt", "after a list"))
# The plan fields on which the two ways to build health have to agree.
AGREED = (
    "status", "total_plans", "projection_failure_count", "projection_failures",
    "storage_status", "storage_corruption_count", "damaged_records",
    "damaged_record_count",
)


class _BadRecord(steps._Reload):
    async def two_changes(self, *, other_first=False):
        """One change with an open step, and a finished one beside it.

        Both are made in the same second, so a list orders them by their ids:
        ``other_first`` says whether the finished one is read first.
        """

        await self.make()
        self.lifecycle.mode = "ok"
        self.lifecycle.verification_status = "verified"
        new_id = self.service._new_id
        start = "00000000" if other_first else "ffffffff"
        with patch.object(
            self.service, "_new_id", lambda: start + new_id()[len(start):]
        ):
            plan = await self.granted(self.service)
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.other_id = plan["plan_id"]
        self.assertEqual(other_first, self.other_id < self.plan_id)

    def service_on(self, which, damage, *, when):
        """A server that meets the damage while it runs, or at its start."""

        if when == "at the start":
            if damage == "another change's record":
                root = self.damaged_copy(None)
                self.put_other_record(root, which)
                return self.start(root)
            return self.start(self.damaged_copy(which, damage))
        root = self.damaged_copy(None)
        service = self.start(root)
        if when == "after a list":
            service.list_plans("", 20)
        if when != "before the check":
            # HAMCP-388: the start no longer reads every record by itself.
            service.health_summary()
        if damage == "another change's record":
            self.put_other_record(root, which)
        else:
            steps.DAMAGES[damage](self.stored(root, which), root)
        return service

    def put_other_record(self, root, which):
        """The whole record of the other change, which stays where it is."""

        pattern = f"{self.other_id}{'' if which == 'plan' else '.*'}.json"
        (other,) = (
            path for path in root.rglob(pattern)
            if path.parent == self.stored(root, which).parent)
        self.stored(root, which).write_bytes(other.read_bytes())

    def each_case(self):
        for which in ("plan", "task"):
            for damage in (
                "corrupt", "unreadable", "wrong identity",
                "another change's record",
            ):
                for when in ("before any read", "after a list", "at the start"):
                    yield which, damage, when

    def assert_page(self, page, code):
        self.assertEqual([self.other_id], [row["plan_id"] for row in page["plans"]])
        self.assertEqual(
            [{"plan_id": self.plan_id, "error_code": code}],
            page["projection_failures"])
        self.assertEqual(1, page["projection_failure_count"])
        self.assertIs(True, page["partial"])

    def assert_health(self, health, which):
        self.assertEqual("degraded", health["status"])
        self.assertEqual(2, health["total_plans"])
        self.assertEqual(1, health["projection_failure_count"])
        (row,) = health["projection_failures"]
        self.assertEqual(
            {"plan_id": self.plan_id, "category": "category_unavailable"}, row)
        self.assertEqual(
            [{
                "kind": "change_plan" if which == "plan" else "execution_task",
                "id": self.plan_id if which == "plan" else self.task_id,
                "state": "unusable",
            }], health["damaged_records"])
        self.assertEqual(1, health["damaged_record_count"])
        self.assertEqual(
            STORAGE_REFUSAL_NEXT_STEP, health["damaged_records_next_step"])
        counts = (
            health["storage_corruption_count"],
            health["execution_tasks"]["storage"]["corruption_count"])
        self.assertEqual((1, 0) if which == "plan" else (0, 1), counts)


class OneBadRecordTests(_BadRecord):
    async def test_the_list_shows_every_other_change(self):
        await self.two_changes()
        await self.assert_lists(self.each_case())

    async def test_the_list_shows_a_change_read_before_the_bad_one(self):
        await self.two_changes(other_first=True)
        await self.assert_lists(
            case for case in self.each_case() if case not in MET_WHILE_READING)

    async def test_the_page_that_meets_the_damage_says_what_it_dropped(self):
        """As for a record that moves: the next page has every other change."""

        await self.two_changes(other_first=True)
        for which, damage, when in MET_WHILE_READING:
            for way in ("sync", "async"):
                with self.subTest(when=when, way=way):
                    service = self.service_on(which, damage, when=when)
                    page = (
                        service.list_plans("", 20) if way == "sync"
                        else await service.async_list_plans("", 20))
                    self.assertEqual([], page["plans"])
                    self.assertEqual(2, page["moved_candidates"])
                    self.assertIs(True, page["partial"])
                    self.assertEqual(
                        [{"plan_id": self.plan_id, "error_code": PLAN_ERROR}],
                        page["projection_failures"])
                    self.assert_page(service.list_plans("", 20), PLAN_ERROR)
                    self.assert_page(
                        await service.async_list_plans("", 20), PLAN_ERROR)

    async def test_a_server_that_has_not_checked_its_records_names_it_too(self):
        """HAMCP-388: the damage comes after the start, before the check."""

        await self.two_changes()
        await self.assert_unchecked()

    async def test_an_unchecked_server_that_reads_the_sound_change_first(self):
        await self.two_changes(other_first=True)
        await self.assert_unchecked()

    async def assert_unchecked(self):
        for which, damage, when in self.each_case():
            if when != "before any read":
                continue
            with self.subTest(record=which, damage=damage):
                code = PLAN_ERROR if which == "plan" else TASK_ERROR
                service = self.service_on(
                    which, damage, when="before the check")
                self.assertIs(False, service.store_checked)
                self.assert_page(service.list_plans("", 20), code)
                service = self.service_on(
                    which, damage, when="before the check")
                self.assert_health(
                    await service.async_health_summary(), which)
                self.assertIs(True, service.store_checked)

    async def assert_lists(self, cases):
        for which, damage, when in cases:
            with self.subTest(record=which, damage=damage, when=when):
                service = self.service_on(which, damage, when=when)
                # A change that is set aside is refused as a whole.
                code = (
                    PLAN_ERROR if which == "plan" or when == "at the start"
                    else TASK_ERROR)
                for _ in range(2):
                    self.assert_page(service.list_plans("", 20), code)
                    self.assert_page(await service.async_list_plans("", 20), code)

    async def test_health_answers_and_names_the_record(self):
        await self.two_changes()
        for which, damage, when in self.each_case():
            for first in ("sync", "async"):
                with self.subTest(
                    record=which, damage=damage, when=when, first=first
                ):
                    service = self.service_on(which, damage, when=when)
                    if first == "sync":
                        service.health_summary()
                    found = [await service.async_health_summary() for _ in range(2)]
                    found.append(service.health_summary())
                    for health in found:
                        self.assert_health(health, which)
                    self.assertEqual(
                        *({key: health[key] for key in AGREED}
                          for health in found[1:]))
                    self.assertEqual(
                        {}, dict(service.f3_runtime._readiness_faults))

    async def test_the_change_itself_stays_refused(self):
        await self.two_changes()
        for which, damage, when in self.each_case():
            with self.subTest(record=which, damage=damage, when=when):
                service = self.service_on(which, damage, when=when)
                await service.async_health_summary()
                with self.assertRaises(GovernanceError):
                    service.get_plan(self.plan_id)
                with self.assertRaises(
                    (GovernanceError, ExecutionTaskStorageError)
                ):
                    await service.apply(self.plan_id, "0" * 64)
                self.assertEqual(self.sent, self.sends())

    async def test_the_downgrade_answer_counts_it(self):
        await self.two_changes()
        for which, damage, when in self.each_case():
            with self.subTest(record=which, damage=damage, when=when):
                service = self.service_on(which, damage, when=when)
                await service.async_health_summary()
                found = (await service.f3_runtime.async_health())[
                    "downgrade_inventory"]
                self.assertEqual("pending", found["status"])
                self.assertLessEqual(1, found["pending"]["parent_not_finished"])

    async def test_each_unusable_record_adds_one_to_the_downgrade_answer(self):
        await self.two_changes()

        async def owed(service):
            await service.async_health_summary()
            found = await service.f3_runtime.async_health()
            return found["downgrade_inventory"]["pending"]["parent_not_finished"]

        before = await owed(self.start(self.damaged_copy(None)))
        for which in ("plan", "task"):
            with self.subTest(record=which):
                root = self.damaged_copy(None)
                service = self.start(root)
                pattern = f"{self.other_id}{'' if which == 'plan' else '.*'}.json"
                (path,) = (
                    path for path in root.rglob(pattern)
                    if path.parent == self.stored(root, which).parent)
                path.write_bytes(b"{")
                self.assertEqual(before + 1, await owed(service))

    async def test_a_store_without_damage_says_nothing_new(self):
        await self.two_changes()
        service = self.start(self.damaged_copy(None))
        for health in (service.health_summary(),
                       await service.async_health_summary()):
            self.assertEqual([], [
                key for key in health if key.startswith("damaged_record")])
            self.assertNotEqual("degraded", health.get("status"))
            self.assertEqual("healthy", health["storage_status"])
        page = service.list_plans("", 20)
        self.assertEqual(2, page["returned"])
        self.assertIs(False, page["partial"])

    async def test_a_passing_read_error_is_listed_again(self):
        """The answer heals; the downgrade answer waits for the restart."""

        await self.two_changes()
        for which in ("plan", "task"):
            with self.subTest(record=which):
                root = self.damaged_copy(None)
                service = self.start(root)
                path = self.stored(root, which)
                good = path.read_bytes()
                steps.DAMAGES["wrong identity"](path, root)
                self.assertEqual(1, service.list_plans("", 20)["returned"])
                path.write_bytes(good)
                service.repository.list()
                service.task_repository.list()
                self.assertEqual(2, service.list_plans("", 20)["returned"])
                health = await service.async_health_summary()
                self.assertEqual(0, health["projection_failure_count"])
                self.assertEqual("degraded", health["status"])
                found = (await service.f3_runtime.async_health())[
                    "downgrade_inventory"]
                self.assertLessEqual(1, found["pending"]["parent_not_finished"])


    async def test_an_unusable_plan_degrades_the_plan_store(self):
        await self.two_changes()
        for which, state in (("plan", "degraded"), ("task", "healthy")):
            with self.subTest(record=which):
                service = self.service_on(which, "corrupt", when="after a list")
                for health in (await service.async_health_summary(),
                               service.health_summary()):
                    self.assertEqual(state, health["storage_status"])
                    self.assertEqual(state, health["storage"]["status"])

    async def test_a_damaged_task_without_its_plan_is_no_missing_plan(self):
        """The record is named, but no row says that a plan is stored."""

        await self.two_changes()
        for when in ("before any read", "after a list"):
            with self.subTest(when=when):
                service = self.service_on("task", "corrupt", when=when)
                self.stored(service.repository.root, "plan").unlink()
                for health in (await service.async_health_summary(),
                               service.health_summary()):
                    self.assertEqual(1, health["total_plans"])
                    self.assertEqual(0, health["projection_failure_count"])
                    self.assertEqual(
                        [("execution_task", self.task_id)],
                        [(row["kind"], row["id"])
                         for row in health["damaged_records"]])
                for page in (service.list_plans("", 20),
                             await service.async_list_plans("", 20)):
                    self.assertEqual(
                        [self.other_id], [row["plan_id"] for row in page["plans"]])
                    self.assertEqual([], page["projection_failures"])

    async def test_health_counts_the_tasks_as_they_are_after_the_plans(self):
        """Another reader finds a damaged task while health reads the plans."""

        await self.two_changes()
        root = self.damaged_copy(None)
        service = self.start(root)
        plans = service.repository.list
        met = []

        def meanwhile():
            found = plans()
            if not met:
                steps.DAMAGES["corrupt"](self.stored(root, "task"), root)
                service.task_repository.list()
                service.task_repository.navigation_metrics()
                met.append(len(service.task_repository.list()))
            return found

        service._health_cache = None
        with patch.object(service.repository, "list", meanwhile):
            health = service.health_summary()
        self.assertEqual([1], met)
        self.assertEqual(1, health["execution_tasks"]["record_count"])
        self.assertEqual(
            1, health["execution_tasks"]["storage"]["corruption_count"])
        self.assertEqual(0, health["execution_tasks"]["nonterminal_tasks"])
        self.assertEqual(1, health["execution_tasks"]["tasks_created"])


class SecretKnownLaterTests(_BadRecord):
    """A stored plan holds a value that became a secret afterwards."""

    SECRET = "local_test_addon"

    @staticmethod
    def handoff(service):
        return EngineeringHandoffProvider(
            governance=SimpleNamespace(require=lambda: service),
            incident=None, dependency_index=None, rest_client=None, health=None)

    async def test_it_is_one_row_without_its_text(self):
        await self.make()
        self.lifecycle.mode = "ok"
        self.lifecycle.verification_status = "verified"
        plan = await self._grant(
            await self.service.create_addon_restart_plan(
                addon_slug=self.SECRET))
        done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", done["task_state"])
        root = self.damaged_copy(None)
        (path,) = root.rglob(f"{plan['plan_id']}.json")
        stored = path.read_bytes()
        for first in ("sync", "async", "list"):
            with self.subTest(first=first):
                service = self.start(root)
                service.sensitive_values = (self.SECRET,)
                if first == "sync":
                    service.health_summary()
                elif first == "list":
                    service.list_plans("", 20)
                for _ in range(2):
                    found = [
                        await service.async_health_summary(),
                        service.health_summary(),
                        service.list_plans("", 20),
                    ]
                    for answer in found:
                        self.assertEqual(1, answer["projection_failure_count"])
                        (row,) = answer["projection_failures"]
                        self.assertEqual(plan["plan_id"], row["plan_id"])
                        self.assertEqual(
                            PLAN_ERROR if "plans" in answer
                            else "category_unavailable",
                            row.get("error_code") or row.get("category"))
                        self.assertNotIn(self.SECRET, json.dumps(answer))
                    self.assertEqual(
                        [self.plan_id],
                        [item["plan_id"] for item in found[2]["plans"]])
                    self.assertIs(True, found[2]["partial"])
                # Not a failed projection: the handoff summary reads this plan
                # itself and says that it is withheld.
                self.assertEqual(
                    {"current": True, "failure_plan_ids": frozenset()},
                    service.projection_index_status())
                self.assertEqual((plan["plan_id"],), service.unsafe_plan_ids())
                (_, coverage, read_ids) = self.handoff(service)._governance_read(
                    {"change_plan_ids": [plan["plan_id"]]})
                self.assertEqual(
                    ["withheld_unsafe_record"], coverage.coverage_limitations)
                self.assertEqual({plan["plan_id"]}, read_ids)
                downgrade = (await service.f3_runtime.async_health())[
                    "downgrade_inventory"]
                # The open change, and the plan that cannot be used.
                self.assertEqual(2, downgrade["pending"]["parent_not_finished"])
                self.assertEqual(stored, path.read_bytes())


class StoreFailureTests(_BadRecord):
    """What no single record explains is still the store's own failure."""

    async def test_two_tasks_for_one_plan(self):
        await self.two_changes()
        root = self.damaged_copy(None)
        service = self.start(root)
        path = self.stored(root, "task")
        text = path.read_text(encoding="utf-8")
        path.with_name(f"{self.plan_id}.{'f' * 32}.json").write_text(
            text.replace(self.task_id, "f" * 32), encoding="utf-8")
        with self.assertRaises(GovernanceError):
            service.list_plans("", 20)
        with self.assertRaises(GovernanceError):
            await service.async_health_summary()

    async def test_the_folder_cannot_be_read(self):
        await self.two_changes()
        service = self.start(self.damaged_copy(None))
        with patch.object(
            service.task_repository, "get_for_plan",
            side_effect=GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR, "Synthetic failure."),
        ), self.assertRaises(GovernanceError):
            service.list_plans("", 20)


    async def test_a_plan_that_no_record_explains_fails_the_list(self):
        await self.two_changes()
        service = self.start(self.damaged_copy(None))
        self.assertEqual(2, service.list_plans("", 20)["returned"])
        self.assertFalse(service.repository.is_unlisted(self.plan_id))
        with patch.object(
            service.repository, "get",
            side_effect=ChangePlanStorageError("Synthetic failure."),
        ), self.assertRaises(GovernanceError) as failed:
            service.list_plans("", 20)
        self.assertEqual(PLAN_ERROR, failed.exception.code.value)


class RecordStaysInPlaceTests(_BadRecord):
    async def test_a_file_that_stays_costs_one_read_each_time(self):
        """One bad file must not make every read decode every record."""

        await self.two_changes()
        replace = os.replace
        foreign = "another change's record"
        for which in ("plan", "task"):
            for damage in ("corrupt", "unreadable", foreign):
                with self.subTest(which=which, damage=damage):
                    root = self.damaged_copy(None)
                    service = self.start(root)
                    store, read, code = (
                        (service.repository, service.repository.get, PLAN_ERROR)
                        if which == "plan" else
                        (service.task_repository,
                         service.task_repository.get_for_plan, TASK_ERROR))
                    bad = self.stored(root, which)

                    def held(source, *args, **kwargs):
                        if Path(source) == bad:
                            raise PermissionError("synthetic: it cannot move")
                        return replace(source, *args, **kwargs)

                    def counters():
                        return (store.index_rebuild_count, store.generation,
                                store.quarantine_generation)

                    if damage == foreign:
                        self.put_other_record(root, which)
                    else:
                        steps.DAMAGES[damage](bad, root)
                    with patch.object(os, "replace", held):
                        service.list_plans("", 20)
                        await service.async_health_summary()
                        before = counters()
                        for _ in range(3):
                            self.assert_page(service.list_plans("", 20), code)
                            self.assert_health(
                                await service.async_health_summary(), which)
                            self.assert_health(service.health_summary(), which)
                            self.assertIsNotNone(read(self.other_id))
                        self.assertEqual(before, counters())
                        self.assertTrue(bad.exists())
                    # A change of another record is still seen at once.
                    (other,) = (
                        path for path in bad.parent.glob(f"{self.other_id}*.json"))
                    kept = other.read_bytes()
                    other.unlink()
                    if which == "task" and damage == foreign:
                        # The bad file now holds the only record of that change.
                        with self.assertRaises(ExecutionTaskStorageError):
                            read(self.other_id)
                    else:
                        self.assertIsNone(read(self.other_id))
                    other.write_bytes(kept)
                    self.assertIsNotNone(read(self.other_id))


class MissingHalfTests(_BadRecord):
    async def test_a_lost_half_is_one_gap(self):
        await self.make()
        for gone, state in (
            (("plan",), "plan_missing"),
            (("task",), "task_missing"),
            (("plan", "task"), "plan_and_task_missing"),
        ):
            with self.subTest(gone=gone):
                root = self.damaged_copy(None)
                for which in gone:
                    self.stored(root, which).unlink()
                service = self.start(root)
                for health in (service.health_summary(),
                               await service.async_health_summary()):
                    self.assertEqual("degraded", health["status"])
                    self.assertEqual([{
                        "kind": "change_plan", "id": self.plan_id,
                        "state": state}], health["damaged_records"])

    async def test_an_ended_change_without_a_record_is_no_gap(self):
        await self.make_ended("succeeded_verified")
        for which in ("plan", "task"):
            with self.subTest(gone=which):
                root = self.damaged_copy(None)
                self.stored(root, which).unlink()
                health = await self.start(root).async_health_summary()
                self.assertNotIn("damaged_records", health)


class ManyBadRecordsTests(_BadRecord):
    async def test_the_rows_are_bounded_and_the_count_is_not(self):
        await self.make()
        root = self.damaged_copy(None)
        folder = self.stored(root, "plan").parent
        for number in range(MAX_HEALTH_DAMAGED_RECORDS + 3):
            (folder / f"{number:032x}.json").write_text("{", encoding="utf-8")
        self.addCleanup(shutil.rmtree, root, True)
        health = await self.start(root).async_health_summary()
        self.assertEqual(
            MAX_HEALTH_DAMAGED_RECORDS, len(health["damaged_records"]))
        self.assertEqual(
            MAX_HEALTH_DAMAGED_RECORDS + 3, health["damaged_record_count"])


if __name__ == "__main__":
    unittest.main()
