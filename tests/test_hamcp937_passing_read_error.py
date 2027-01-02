"""HAMCP-937: a stored plan that could not be read, for a moment or for longer.

A plan whose content was read and refused is not looked for again while its
file stays the same. A plan that could not be read may be a good one: a scan
says nothing about it. It stays indexed as it was, and one that had no entry
is tried again by the next look at the store's index, or it stays hidden
although nothing is wrong with it. The server's list of plans is no such look:
it shows the plan again after the next periodic pass. That holds for the only
stored plan and beside healthy ones.

Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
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
from tests import test_dashboard_update_mvp as dashboard  # noqa: E402
from tests import test_dev14_configuration_plans as configuration  # noqa: E402
from tests import test_governance as governance  # noqa: E402
from tests import test_hamcp777_set_aside_records as records  # noqa: E402
from tests import test_hamcp779_creation_gate as gate  # noqa: E402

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
READ_BYTES = Path.read_bytes


def files_below(*folders):
    """Every record as it is on the disk, also while a test says otherwise."""

    return {path: READ_BYTES(path) for folder in folders
            for path in folder.rglob("*.json")}


@contextmanager
def unreadable(which, error):
    """Every read of these files fails; their folder and stamps are fine.

    ``which``: the path of a file, or the stem or stems of its name.
    """

    met = []
    named = (which,) if isinstance(which, str) else which
    with_evidence, plain = storage._read_record_text, Path.read_text

    def refuse(path):
        if which == path or (
            not isinstance(which, Path) and path.stem in named
        ):
            met.append(path)
            raise error

    def read_with_evidence(path):
        refuse(path)
        return with_evidence(path)

    def read_plain(path, *args, **kwargs):
        refuse(path)
        return plain(path, *args, **kwargs)

    def read_binary(path):
        refuse(path)
        return READ_BYTES(path)

    with (
        patch.object(storage, "_read_record_text", read_with_evidence),
        patch.object(Path, "read_text", read_plain),
        patch.object(Path, "read_bytes", read_binary),
    ):
        yield met


@contextmanager
def out_of_reach(path, error):
    """This file can be neither read nor looked at; its folder is fine."""

    looks = []

    def refused(real):
        def look(target=".", *args, **kwargs):
            if isinstance(target, (str, Path)) and Path(target) == path:
                looks.append(target)
                raise error
            return real(target, *args, **kwargs)
        return look

    with (
        unreadable(path, error) as met,
        patch.object(storage.os, "stat", refused(storage.os.stat)),
        patch.object(storage.os, "lstat", refused(storage.os.lstat)),
    ):
        yield met, looks


class ServiceCase(unittest.IsolatedAsyncioTestCase):
    """The whole service. The plan under test, and healthy ones if named."""

    ADDON, OTHER, THIRD = "local_test_addon", "local_other_addon", "local_third"

    _start = restarts.Beta11RestartReconciliationTests.asyncSetUp
    _stop = restarts.Beta11RestartReconciliationTests.asyncTearDown
    _grant = restarts.Beta11RestartReconciliationTests._grant

    async def each(self, check, *more):
        """A fresh store for each scan, each error and each of ``more``."""

        for scan in SCANS:
            for number in PASSING:
                for item in more or (None,):
                    await self._start()
                    try:
                        with self.subTest(scan=scan, item=item,
                                          error=errno.errorcode[number]):
                            await check(
                                scan, OSError(number, "made up"), item)
                    finally:
                        await self._stop()

    def again(self, plans=None):
        """The same store, met by a new service."""

        return ChangeGovernanceService(
            plans or ChangePlanRepository(self.root), restarts.LegacyGateway(),
            now=self.clock, lifecycle_gateway=self.gateway,
        )

    async def scan(self, scan):
        """One full scan of the store."""

        if scan == "start":
            self.service = self.again()
            # HAMCP-388: the full check of the records follows the start.
            self.service.health_summary()
        elif scan == "list":
            self.service.repository.list()
        else:
            await self.service.async_health_summary()

    async def one_bad_look(self, scan, error, plan_id):
        """The error meets one full scan. The reads after it are good."""

        with unreadable(plan_id, error) as met:
            await self.scan(scan)
        self.assertTrue(met)

    async def new_plan(self, addon=ADDON):
        return (await self.service.create_addon_restart_plan(
            addon_slug=addon))["plan"]["plan_id"]

    async def waiting(self, addon=ADDON):
        plan = (await self.service.create_addon_restart_plan(
            addon_slug=addon))["plan"]
        self.service.approve(plan["plan_id"], plan["plan_hash"])
        return plan["plan_id"]

    async def sent(self, addon=ADDON):
        """A restart that was sent, with no task record left."""

        plan = await self._grant(
            await self.service.create_addon_restart_plan(addon_slug=addon))
        self.gateway.mode = "ambiguous"
        self.gateway.verification_status = "pending"
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        task = self.service.task_repository.get_for_plan(plan["plan_id"])
        (record,) = self.root.rglob(f"*{task.task_id}*.json")
        record.unlink()
        self.gateway.mode = "success"
        self.service = self.again()
        return plan["plan_id"]

    def on_the_page(self):
        return {row["plan_id"]
                for row in self.service.pending_external_reviews()}

    def stored(self, plan_id):
        return self.service.repository.read_for_inspection(plan_id)

    async def look_after_sent(self):
        self.clock.value += timedelta(seconds=45)
        await self.service.reconcile_execution_tasks(trigger="periodic")
        await self.service.reconcile_operational_plans(trigger="periodic")

    def assert_applied(self, plan_id):
        found = self.stored(plan_id)
        self.assertEqual(
            (PlanStatus.APPLIED, "applied_verified"),
            (found.status, found.execution_outcome))


ALONE_OR_NOT = ("the only plan", "beside a healthy one")


class PassingErrorTests(ServiceCase):
    """One scan met the error. Every read after it is good."""

    async def test_a_waiting_plan_is_back_on_the_approval_page(self):
        async def check(scan, error, beside):
            plan_id = await self.waiting()
            expected = {plan_id}
            if beside == ALONE_OR_NOT[1]:
                expected.add(await self.waiting(self.OTHER))
            await self.one_bad_look(scan, error, plan_id)
            self.assertEqual(expected, self.on_the_page())
            listed = self.service.list_plans(limit=10)["plans"]
            self.assertEqual(expected, {row["plan_id"] for row in listed})

        await self.each(check, *ALONE_OR_NOT)

    async def test_a_new_plan_supersedes_the_one_that_was_not_read(self):
        async def check(scan, error, beside):
            old = await self.waiting()
            other = (await self.waiting(self.OTHER)
                     if beside == ALONE_OR_NOT[1] else None)
            await self.one_bad_look(scan, error, old)
            new = await self.new_plan()
            self.assertEqual(PlanStatus.SUPERSEDED, self.stored(old).status)
            self.assertNotEqual(
                PlanStatus.SUPERSEDED, self.stored(new).status)
            if other is not None:
                self.assertEqual({other}, self.on_the_page())

        await self.each(check, *ALONE_OR_NOT)

    async def test_a_sent_restart_without_a_task_record_finishes(self):
        async def check(scan, error, beside):
            sent = [await self.sent()]
            if beside == ALONE_OR_NOT[1]:
                sent.append(await self.sent(self.OTHER))
            dispatched = self.gateway.dispatch_count
            self.gateway.verification_status = "verified"
            await self.one_bad_look(scan, error, sent[0])
            await self.look_after_sent()
            for plan_id in sent:
                self.assert_applied(plan_id)
            self.assertEqual(dispatched, self.gateway.dispatch_count)

        await self.each(check, *ALONE_OR_NOT)


class ListAloneTests(ServiceCase):
    """The server's list as the only reader after a start met the error.

    The list does not read a record on the event loop to bring its index up
    to date. It says that it is partial, and the periodic pass brings the
    plan back.
    """

    async def page(self):
        found = await self.service.async_list_plans(limit=10)
        return (
            {row["plan_id"] for row in found["plans"]}, found["partial"],
            [row["plan_id"] for row in found["projection_failures"]])

    async def test_the_plan_is_back_after_the_next_periodic_pass(self):
        for number in PASSING:
            for beside in ALONE_OR_NOT:
                with self.subTest(beside=beside,
                                  error=errno.errorcode[number]):
                    await self._start()
                    try:
                        await self.check(OSError(number, "made up"), beside)
                    finally:
                        await self._stop()

    async def check(self, error, beside):
        plan_id = await self.waiting()
        healthy = (set() if beside == ALONE_OR_NOT[0]
                   else {await self.waiting(self.OTHER)})
        await self.one_bad_look("start", error, plan_id)
        for _ in range(3):
            self.assertEqual((healthy, True, [plan_id]), await self.page())
            await asyncio.sleep(0.02)
        await self.service.reconcile_operational_plans(trigger="periodic")
        await self.settled()
        self.assertEqual(({plan_id, *healthy}, False, []), await self.page())

    async def settled(self):
        """The list's own index follows in the background."""

        for _ in range(100):
            if not (await self.page())[1]:
                return
            await asyncio.sleep(0.02)


class LastingErrorTests(ServiceCase):
    """The disk keeps failing for one plan; the plan beside it is healthy."""

    async def test_the_approval_page_shows_the_healthy_plan(self):
        async def check(scan, error, _):
            bad = await self.waiting()
            good = await self.waiting(self.OTHER)
            with unreadable(bad, error):
                await self.scan(scan)
                for _ in range(3):
                    self.assertEqual({good}, self.on_the_page())
            self.assertEqual({bad, good}, self.on_the_page())

        await self.each(check)

    async def test_no_plan_is_stored_beside_the_one_that_cannot_be_read(self):
        """Refused as on the base, with nothing stored and nothing changed."""

        async def check(scan, error, addon):
            bad = await self.waiting()
            good = await self.waiting(self.OTHER)
            with unreadable(bad, error):
                await self.scan(scan)
                before = files_below(self.root)
                for _ in range(2):
                    with self.assertRaises(GovernanceError) as refused:
                        await self.new_plan(addon)
                    self.assertEqual(
                        ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                        refused.exception.code)
                    self.assertEqual(before, files_below(self.root))
            new = await self.new_plan(addon)
            self.assertEqual(
                {good} if addon == self.ADDON else {bad, good},
                self.on_the_page())
            self.assertIsNotNone(self.stored(new))

        await self.each(check, self.ADDON, self.THIRD)

    async def test_the_other_sent_restart_finishes(self):
        async def check(scan, error, _):
            bad = await self.sent()
            good = await self.sent(self.OTHER)
            dispatched = self.gateway.dispatch_count
            self.gateway.verification_status = "verified"
            with unreadable(bad, error):
                await self.scan(scan)
                await self.look_after_sent()
                self.assert_applied(good)
            self.assertNotEqual(PlanStatus.APPLIED, self.stored(bad).status)
            await self.look_after_sent()
            self.assert_applied(bad)
            self.assertEqual(dispatched, self.gateway.dispatch_count)

        await self.each(check)

    async def test_looks_do_not_scan_the_store_again(self):
        """Nor does a health answer start over for the plan it cannot read."""

        async def check(scan, error, _):
            bad = await self.waiting()
            await self.waiting(self.OTHER)
            with unreadable(bad, error) as met:
                await self.scan(scan)
                plans = self.service.repository
                self.on_the_page()
                before = (plans.full_history_scan_count,
                          plans.index_rebuild_count, plans.generation)
                for _ in range(4):
                    met.clear()
                    plans.navigation_plan_ids(limit=10)
                    # Kept entries need no look; a noted file costs one.
                    self.assertEqual(int(scan == "start"), len(met))
                self.assertEqual(before, (
                    plans.full_history_scan_count, plans.index_rebuild_count,
                    plans.generation))
                await self.service.async_health_summary()
                changed = (plans.index_rebuild_count, plans.generation)
                for _ in range(3):
                    await self.service.async_health_summary()
                    self.assertEqual(
                        changed, (plans.index_rebuild_count, plans.generation))

        await self.each(check)


class HealthTests(ServiceCase):
    """Health answers, and names the plan while it cannot be read."""

    async def test_the_plan_is_counted_and_named_until_it_is_read(self):
        async def check(scan, error, beside):
            plan_id = await self.waiting()
            count = 1
            if beside == ALONE_OR_NOT[1]:
                await self.waiting(self.OTHER)
                count = 2

            async def health():
                found = await self.service.async_health_summary()
                self.assertEqual(count, found["total_plans"])
                return (
                    [row["plan_id"] for row in found["projection_failures"]],
                    found["pending_plan_approvals"],
                )

            with unreadable(plan_id, error):
                await self.scan(scan)
                for _ in range(3):
                    self.assertEqual(([plan_id], count - 1), await health())
            for _ in range(2):
                self.assertEqual(([], count), await health())
            # A start forgets it; until then the damaged records name it.
            named = [{"kind": "change_plan", "id": plan_id, "state": "unusable"}]
            self.assertEqual(named, (
                await self.service.async_health_summary())["damaged_records"])
            self.service = self.again()
            self.assertNotIn(
                "damaged_records", await self.service.async_health_summary())

        await self.each(check, *ALONE_OR_NOT)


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
                    self.assertTrue(plans.navigation_current())
                    self.assertEqual(
                        (self.only,), plans.navigation_plan_ids(limit=10))


class UnreadFilesTests(records.StoreCase):
    """The files that no scan could read and that had no entry before."""

    def start_without(self, *plan_ids):
        with unreadable(plan_ids, OSError(errno.EIO, "made up")):
            return ChangePlanRepository(self.root)

    def test_one_failed_read_for_each_look_whatever_the_number_of_files(self):
        good, *bad = (self.plan() for _ in range(4))
        plans = self.start_without(*bad)
        tried = []
        with unreadable(bad, OSError(errno.EIO, "made up")) as met:
            for _ in range(6):
                met.clear()
                self.assertEqual((good,), plans.navigation_plan_ids(limit=10))
                (path,) = met
                tried.append(path.stem)
        # Each in its turn: one that stays bad does not hide another.
        self.assertEqual(set(bad), set(tried[:3]))
        self.assertEqual(tried[:3], tried[3:])
        self.assertEqual(
            {good, *bad}, set(plans.navigation_plan_ids(limit=10)))

    def test_one_that_is_good_again_is_back_while_others_stay_bad(self):
        bad, good = self.plan(), self.plan()
        plans = self.start_without(bad, good)
        before = plans.index_rebuild_count
        with unreadable(bad, OSError(errno.EIO, "made up")):
            for _ in range(2):
                found = plans.navigation_plan_ids(limit=10)
        self.assertEqual((good,), found)
        # What was made from the index before is out of date.
        self.assertEqual(before + 1, plans.index_rebuild_count)

    def test_one_that_turns_out_damaged_or_gone_is_not_tried_again(self):
        for name, change in (
            ("another plan", lambda path: path.write_bytes(
                records.plan_bytes(uuid.uuid4().hex))),
            ("gone", Path.unlink),
        ):
            with self.subTest(name):
                bad = self.plan()
                plans = self.start_without(bad)
                change(self.plan_file(bad))
                self.assertEqual((), plans.navigation_plan_ids(limit=10))
                with unreadable(bad, AssertionError("read again")):
                    self.assertEqual((), plans.navigation_plan_ids(limit=10))
                self.plan_file(bad).unlink(missing_ok=True)

    def test_a_folder_that_changes_keeps_the_entry_there_was(self):
        """An outside change makes the next look a full scan."""

        bad = self.plan()
        plans = ChangePlanRepository(self.root)
        entry = plans._entries[bad]
        added = self.plan()
        with unreadable(bad, OSError(errno.EIO, "made up")):
            plans._observed_directory_token = None
            self.assertEqual(
                {bad, added}, set(plans.navigation_plan_ids(limit=10)))
        self.assertEqual(entry, plans._entries[bad])
        self.assertEqual({}, plans._unread)

    def test_one_plan_in_both_folders_is_still_ambiguous(self):
        """Whichever of the two files is the one that cannot be read."""

        bad = self.plan()
        plans = ChangePlanRepository(self.root)
        copy = plans.operational_root / f"{bad}.json"
        copy.write_bytes(self.plan_file(bad).read_bytes())
        for which in (self.plan_file(bad), copy, bad):
            with (
                self.subTest(which=which),
                unreadable(which, OSError(errno.EIO, "made up")),
            ):
                with self.assertRaisesRegex(
                    ChangePlanStorageError, "Ambiguous"
                ):
                    records.health(plans)

    def assert_ambiguous(self, look, plans=None):
        """Refused before anything of the look is used, records untouched."""

        def index():
            return plans and (
                dict(plans._entries), dict(plans._unread), plans.generation,
                plans.index_rebuild_count)

        files, before = files_below(self.root), index()
        with self.assertRaisesRegex(ChangePlanStorageError, "Ambiguous"):
            look()
        self.assertEqual(before, index())
        self.assertEqual(files, files_below(self.root))

    def test_two_copies_that_no_look_ever_read_are_ambiguous(self):
        """No earlier entry and no readable copy says which one counts."""

        bad = self.plan()
        plans = self.start_without(bad)
        self.assertEqual(({}, [bad]), (plans._entries, list(plans._unread)))
        copy = plans.operational_root / f"{bad}.json"
        copy.write_bytes(self.plan_file(bad).read_bytes())
        with unreadable(bad, OSError(errno.EIO, "made up")) as met:
            self.assert_ambiguous(lambda: records.health(plans), plans)
            self.assertEqual({copy, self.plan_file(bad)}, set(met))
            self.assert_ambiguous(lambda: ChangePlanRepository(self.root))

    def test_a_name_that_is_no_plan_id_stops_nothing(self):
        (self.root / "notes.json").write_bytes(b"{}")
        plans = self.start_without("notes")
        with unreadable("notes", OSError(errno.EIO, "made up")):
            self.assertEqual((), plans.active_plan_ids())

    def test_a_survey_that_sets_one_aside_ends_the_look_for_it(self):
        """Or it would stop every new plan as one that may be open."""

        good, bad = self.plan(), self.plan()
        plans = self.start_without(bad)
        plans.replace_set_aside(records.SetAsideRecords(
            plan_ids=frozenset({bad}), bad_plans=frozenset({bad})))
        with unreadable(bad, AssertionError("read again")):
            self.assertEqual((good,), plans.navigation_plan_ids(limit=10))
            self.assertNotIn(bad, plans.active_plan_ids())

    def test_a_plan_that_came_back_and_cannot_be_looked_at_is_kept(self):
        """The repeated survey of a start goes on; the plan is not lost."""

        for number in PASSING:
            with self.subTest(error=errno.errorcode[number]):
                self.setUp()
                good, back = self.plan(), self.plan()
                plans = ChangePlanRepository(
                    self.root, set_aside=records.SetAsideRecords(
                        plan_ids=frozenset({back}),
                        bad_plans=frozenset({back})))
                error = OSError(number, "made up")
                with out_of_reach(self.plan_file(back), error) as (_, looks):
                    plans.replace_set_aside(records.SetAsideRecords())
                    self.assertTrue(looks)
                    self.assertEqual(good, plans.get(good).plan_id)
                    # Not "gone": it counts as one that may be open.
                    self.assertEqual((back,), plans.active_plan_ids())
                self.assertEqual(
                    {good, back}, {plan.plan_id for plan in plans.list()})

    def test_a_plan_that_came_back_is_kept_when_neither_place_can_be_seen(self):
        """A plan has two possible files. "Not found" for none of them."""

        for number in PASSING:
            with self.subTest(error=errno.errorcode[number]):
                self.setUp()
                good, back = self.plan(), self.plan()
                plans = ChangePlanRepository(
                    self.root, set_aside=records.SetAsideRecords(
                        plan_ids=frozenset({back}),
                        bad_plans=frozenset({back})))
                self.assertEqual((good,), plans.navigation_plan_ids(limit=10))
                rebuilds = plans.index_rebuild_count
                error = OSError(number, "made up")
                other = plans.operational_root / f"{back}.json"
                with (
                    out_of_reach(other, error),
                    out_of_reach(self.plan_file(back), error),
                ):
                    plans.replace_set_aside(records.SetAsideRecords())
                    # Not "gone": it counts as one that may be open.
                    self.assertEqual((back,), plans.active_plan_ids())
                    self.assertEqual(rebuilds + 1, plans.index_rebuild_count)
                    self.assertEqual(
                        (good,), plans.navigation_plan_ids(limit=10))
                    with self.assertRaises((OSError, ChangePlanStorageError)):
                        plans.get(back)
                    self.assertEqual(good, plans.get(good).plan_id)
                # Readable again: found without a restart.
                self.assertEqual(
                    {good, back}, set(plans.navigation_plan_ids(limit=10)))
                self.assertEqual(back, plans.get(back).plan_id)

    def test_the_start_goes_on(self):
        bad = self.plan()
        plans = self.start_without(bad)
        with unreadable(bad, OSError(errno.EIO, "made up")):
            self.assertEqual((bad,), plans.active_plan_ids())
            self.assertEqual(
                0, plans.recover_incomplete("2026-12-28T12:00:00+00:00"))


class SecondCopyTests(ServiceCase):
    """A valid operational plan and a copy of it that no look ever read."""

    asyncSetUp, asyncTearDown = ServiceCase._start, ServiceCase._stop

    async def test_the_valid_one_does_not_hide_the_other(self):
        plan_id = await self.waiting()
        (valid,) = self.root.rglob(f"{plan_id}.json")
        self.assertEqual(
            self.service.repository.operational_root, valid.parent)
        content = valid.read_bytes()
        valid.unlink()
        copy = self.root / valid.name
        copy.write_bytes(content)
        with unreadable(copy, OSError(errno.EIO, "made up")):
            plans = ChangePlanRepository(self.root)
            self.assertEqual(({}, {plan_id: copy}),
                             (plans._entries, plans._unread))
            valid.write_bytes(content)
            before = plans.generation, files_below(self.root)
            with self.assertRaisesRegex(ChangePlanStorageError, "Ambiguous"):
                await plans.collect_health(
                    checkpoint=lambda: None, watch=lambda _path: None)
            self.assertEqual(({}, {plan_id: copy}),
                             (plans._entries, plans._unread))
            self.assertEqual(
                before, (plans.generation, files_below(self.root)))


class TaskTests(records.StoreCase):
    """The same question for tasks: nothing is lost there."""

    def test_an_unreadable_task_keeps_its_plan_and_comes_back(self):
        for scan in SCANS:
            for number in PASSING:
                with self.subTest(scan=scan, error=errno.errorcode[number]):
                    self.setUp()
                    self.check(scan, OSError(number, "made up"))

    def check(self, scan, error):
        tasks = records.ExecutionTaskRepository(self.root)
        bad, good = self.task(tasks), self.task(tasks)
        both = {bad.task_id, good.task_id}
        self.assertEqual(both, set(tasks.nonterminal_task_ids()))
        with unreadable(self.task_file(bad).stem, error) as met:
            if scan == "start":
                tasks = records.ExecutionTaskRepository(self.root)
            elif scan == "list":
                tasks.rebuild_navigation_index()
            else:
                listed = records.health(tasks)
                self.assertEqual([good.task_id], [i.task_id for i in listed])
            self.assertTrue(met)
            self.assertEqual((good.task_id,), tasks.nonterminal_task_ids())
            rebuilt = tasks.index_rebuild_count
            for _ in range(3):
                self.assertEqual(
                    good.task_id, tasks.get_for_plan(good.plan_id).task_id)
            self.assertEqual(rebuilt, tasks.index_rebuild_count)
            # Not "this plan has no task", and no second one for it.
            before = files_below(self.root)
            with self.assertRaises(records.ExecutionTaskStorageError):
                tasks.get_for_plan(bad.plan_id)
            with self.assertRaisesRegex(
                records.ExecutionTaskStorageError, "already reserved"
            ):
                self.task(tasks, bad.plan_id)
            self.assertEqual(before, files_below(self.root))
        self.assertEqual(both, set(tasks.nonterminal_task_ids()))
        self.assertEqual(
            bad.task_id, tasks.get_for_plan(bad.plan_id).task_id)

    def test_a_task_that_cannot_be_looked_at_stops_no_other_plan(self):
        for scan in ("start", "list", "new file"):
            for number in PASSING:
                with self.subTest(scan=scan, error=errno.errorcode[number]):
                    self.setUp()
                    self.check_look(scan, OSError(number, "made up"))

    def check_look(self, scan, error):
        tasks = records.ExecutionTaskRepository(self.root)
        good = self.task(tasks)
        # Another store writes the file: this one meets it as a new name.
        writer = tasks if scan != "new file" else (
            records.ExecutionTaskRepository(self.root))
        bad = self.task(writer)
        path = self.task_file(bad)
        both = {bad.task_id, good.task_id}
        with out_of_reach(path, error) as (met, looks):
            if scan == "start":
                tasks = records.ExecutionTaskRepository(self.root)
            elif scan == "list":
                tasks.rebuild_navigation_index()
            self.assertEqual((good.task_id,), tasks.nonterminal_task_ids())
            self.assertTrue(met)
            self.assertTrue(looks)
            self.assertEqual(
                good.task_id, tasks.get_for_plan(good.plan_id).task_id)
            # The file stays named, and it does not make each look a scan.
            self.assertEqual(
                (tasks._name_ids(path.name),), tasks.unusable_records())
            rebuilt = tasks.index_rebuild_count
            for _ in range(3):
                self.assertEqual(
                    (good.task_id,), tasks.nonterminal_task_ids())
            self.assertEqual(rebuilt, tasks.index_rebuild_count)
            # Its own plan is refused, and gets no second task.
            before = files_below(self.root)
            with self.assertRaises(records.ExecutionTaskStorageError):
                tasks.get_for_plan(bad.plan_id)
            with self.assertRaises(records.ExecutionTaskStorageError):
                self.task(tasks, bad.plan_id)
            self.assertEqual(before, files_below(self.root))
            # Another plan can still get its task.
            both.add(self.task(tasks).task_id)
        self.assertEqual(both, set(tasks.nonterminal_task_ids()))
        self.assertEqual(
            bad.task_id, tasks.get_for_plan(bad.plan_id).task_id)

    def test_only_not_found_says_that_a_task_is_gone(self):
        """A file that left between the listing and the read is not named."""

        tasks = records.ExecutionTaskRepository(self.root)
        gone, good = self.task(tasks), self.task(tasks)
        path, load = self.task_file(gone), tasks._load

        def leave_first(target, **kwargs):
            if target == path:
                path.unlink(missing_ok=True)
            return load(target, **kwargs)

        with patch.object(tasks, "_load", leave_first):
            tasks.rebuild_navigation_index()
        self.assertEqual({}, tasks._passed_over)
        self.assertEqual((good.task_id,), tasks.nonterminal_task_ids())


class CreationCase:
    """A creator that stored its new plan before it looked at the old ones."""

    async def test_nothing_is_stored_beside_a_plan_that_cannot_be_read(self):
        old = (await self.create())["plan_id"]
        store = self.repository
        for scan in SCANS:
            with self.subTest(scan=scan):
                with unreadable(old, OSError(errno.EIO, "made up")):
                    if scan == "start":
                        store = ChangePlanRepository(store.root)
                        self.service.repository = store
                    elif scan == "list":
                        store.list()
                    else:
                        await store.collect_health(
                            checkpoint=lambda: None, watch=lambda _path: None)
                    before = self.plan_files()
                    with self.assertRaises(GovernanceError) as refused:
                        await self.create()
                    self.assertEqual(
                        ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                        refused.exception.code)
                    self.assertEqual(before, self.plan_files())
        new = (await self.create())["plan_id"]
        self.assertEqual(
            (PlanStatus.SUPERSEDED, False),
            (store.get(old).status,
             store.get(new).status is PlanStatus.SUPERSEDED))

    def plan_files(self):
        """Without the dashboard artifacts, which are written before."""

        store = self.repository
        return {path: READ_BYTES(path)
                for folder in (store.root, store.operational_root)
                for path in folder.glob("*.json")}


class AutomationCreationTests(CreationCase, governance.GovernanceTestCase):
    create = governance.GovernanceTestCase.update_plan


class ConfigurationCreationTests(
    CreationCase, configuration.ConfigurationPlanTestCase
):
    create = configuration.ConfigurationPlanTestCase.create_hvac_plan


class DashboardCreationTests(CreationCase, unittest.IsolatedAsyncioTestCase):
    asyncSetUp = dashboard.DashboardUpdateRuntimeTests.asyncSetUp
    asyncTearDown = dashboard.DashboardUpdateRuntimeTests.asyncTearDown
    create = dashboard.DashboardUpdateRuntimeTests._plan


class CreationOrderTests(unittest.TestCase):
    def test_each_creator_looks_at_the_old_plans_before_it_stores_the_new(self):
        seen = set()
        for path, name, node in gate.package_functions():
            if path != "governance/service.py" or name not in gate.CREATORS:
                continue
            seen.add(name)
            with self.subTest(creator=name):
                (look,) = gate.calls(node, {"_supersede_prior"})
                stores = gate.calls(node, {"_record"})
                self.assertTrue(stores)
                for store in stores:
                    self.assertLess(look.lineno, store.lineno)
        self.assertEqual(gate.CREATORS, seen)


if __name__ == "__main__":
    unittest.main()
