"""HAMCP-920: a plan folder that cannot be listed is an error, not an empty one.

``Path.glob`` hides a listing that fails. The plan store then looked empty and
healthy, and a restart was proven beside plans nobody could read. ``stat`` of
the folder works in every case here; only its listing is refused.

Three ways to refuse it. ``REFUSED`` is real: the folder loses its read mode.
Root may list such a folder all the same, so that part is skipped for root.
The other two replace ``os.scandir``, which the store looks up at each call on
Python 3.12 and on 3.13, so the made-up error reaches it on both; ``MIDDLE``
gives one name first.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tests import test_beta34_historical_policy_projection as beta34
from tests import test_hamcp732_restart_apply as core_restarts
from tests import test_hamcp809_addon_restart_service as addon_restarts
from tests import test_hamcp879_damaged_record_start as starts
from tests.f3_operational_fixtures import ProductRuntimeSnapshot
from tests.hamcp878_fixtures import MIDDLE, OPENING, FailedListing
from tests.support.core_signed_reference_required import signed_reference_required
from tests.test_hamcp809_addon_lifecycle import gateway

from ha_mcp_engineering import application
from ha_mcp_engineering.governance.runtime import storage_refusal_code
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.governance.storage import (
    ChangePlanRepository,
    ChangePlanStorageError,
)
from ha_mcp_engineering.tools import governance as governance_tools

REFUSED = "read mode gone"
WAYS = (REFUSED, OPENING, MIDDLE)
OPERATIONAL = "operational-administration-v3"
FOLDERS = ("", OPERATIONAL)


@contextmanager
def unlisted(folder, how, *, moved=True):
    """``folder`` with its listing refused; ``stat`` still answers.

    An index that is filled looks again only when a time stamp of a folder
    has moved. It is moved here, unless ``moved`` is false: a coarse file
    clock can hide the change that a new mode makes.
    """

    if moved:
        move_stamp(folder)
    if how == REFUSED:
        mode = folder.stat().st_mode & 0o777
        folder.chmod(0o300)
        try:
            yield
        finally:
            folder.chmod(mode)
        return
    failed = FailedListing(folder, how)
    with patch.object(os, "scandir", failed):
        yield
    assert failed.failed, "the made-up error reached nobody"


def move_stamp(folder):
    state = folder.stat()
    os.utime(folder, ns=(state.st_atime_ns, state.st_mtime_ns + 10**9))


@contextmanager
def without_stat(folder):
    """The failure the store already knew: its own ``stat`` of ``folder``."""

    token, stat = ChangePlanRepository._directory_token, Path.stat

    def refused(path, **kwargs):
        if path == folder:
            raise PermissionError(13, "made up")
        return stat(path, **kwargs)

    def looked(repository):
        with patch.object(Path, "stat", refused):
            return token(repository)

    with patch.object(ChangePlanRepository, "_directory_token", looked):
        yield


def cases(*ways):
    """Each folder and each way that this user can meet."""

    return [
        (name, how) for name in FOLDERS for how in ways or WAYS
        if how != REFUSED or os.geteuid() != 0
    ]


async def full_listing(repository):
    repository.list()


async def health_collection(repository):
    """What the public ``get_server_health`` reads of the store."""

    await repository.collect_health(checkpoint=lambda: None, watch=lambda path: None)


# The readers that always list both folders, also with a filled index.
READERS = (full_listing, health_collection)


class RefusedFolderTests(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "root lists a folder without read mode; "
                     "the made-up errors still run")
    def test_the_real_refusal_leaves_stat(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            with unlisted(folder, REFUSED):
                self.assertTrue(folder.stat())
                with self.assertRaises(PermissionError):
                    os.scandir(folder)
            self.assertEqual([], os.listdir(folder))


class PlanFolderTests(addon_restarts._ServiceHarness):
    """The store itself, with one plan in each of its two folders."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.root = self.repository.root
        await self.service(gateway(self.supervisor)).create_addon_restart_plan(
            addon_slug="core_vlc")
        value = json.loads(beta34.FIXTURE_PATHS[1].read_bytes())
        self.record = self.root / f"{value['plan_id']}.json"
        self.record.write_text(
            json.dumps(value, sort_keys=True, separators=(",", ":")))
        self.repository = self.opened()
        self.assertEqual([1, 1], [
            len(list((self.root / name).glob("*.json"))) for name in FOLDERS])

    def opened(self):
        return ChangePlanRepository(self.root)

    def watched(self):
        """The store, opened anew, and what a restart reads of it."""

        self.repository = self.opened()
        snapshot = ProductRuntimeSnapshot(
            Path(self.temp.name), service=self.service(gateway(self.supervisor)))

        def status():
            values = snapshot()
            return tuple(values[f"governance_{key}"]
                         for key in ("storage_status", "plan_count"))

        return self.repository, status

    async def test_it_is_an_error_and_the_last_good_index_stays(self):
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                repository, status = self.watched()
                self.assertEqual(("healthy", 2), status())
                index = dict(repository._entries)
                with unlisted(self.root / name, how):
                    self.assertEqual(("error", 0), status())
                    # Not marked current: each question lists again.
                    for _question in range(3):
                        looks = repository.index_invalidation_count
                        with self.assertRaises(ChangePlanStorageError) as raised:
                            repository.health()
                        self.assertEqual(
                            looks + 1, repository.index_invalidation_count)
                        self.assertEqual(index, repository._entries)
                    self.assertEqual(
                        "Unable to list governance storage", str(raised.exception))
                    self.assertEqual(("error", 0), status())
                self.assertEqual(("healthy", 2), status())
                self.assertEqual(index, repository._entries)

    async def test_a_listing_that_failed_for_another_reader_is_not_forgotten(self):
        """Nothing moves the time stamps here; only the failed listing tells it.

        It must last as long as the fault does, not only for the first question.
        """

        for reader in READERS:
            for name, how in cases(OPENING, MIDDLE):
                with self.subTest(reader=reader.__name__,
                                  folder=name or "plans", how=how):
                    repository, status = self.watched()
                    self.assertEqual(("healthy", 2), status())
                    index = dict(repository._entries)
                    stamps = repository._directory_token()
                    self.assertTrue(repository._directory_token_current())
                    with unlisted(self.root / name, how, moved=False):
                        with self.assertRaises((OSError, ChangePlanStorageError)):
                            await reader(repository)
                        self.assertEqual(stamps, repository._directory_token())
                        for _question in range(3):
                            self.assertEqual(("error", 0), status())
                            self.assertEqual(index, repository._entries)
                        self.assertEqual(stamps, repository._directory_token())
                    self.assertEqual(("healthy", 2), status())
                    self.assertEqual(index, repository._entries)

    async def test_a_record_that_came_meanwhile_is_seen_afterwards(self):
        """Nothing of the failed look is kept."""

        self.record.rename(self.root.parent / "kept.json")
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                repository = self.opened()
                self.assertEqual(1, repository.health()["total_plans"])
                shutil.copy(self.root.parent / "kept.json", self.record)
                with unlisted(self.root / name, how):
                    with self.assertRaises(ChangePlanStorageError):
                        repository.health()
                self.assertEqual(2, repository.health()["total_plans"])
                self.record.unlink()

    async def test_an_empty_index_is_an_error_too(self):
        """The time stamps did not move, so only the empty index looks."""

        for path in self.root.rglob("*.json"):
            path.unlink()
        for name, how in cases(OPENING, MIDDLE):
            with self.subTest(folder=name or "plans", how=how):
                repository = self.opened()
                self.assertEqual(0, repository.health()["total_plans"])
                with unlisted(self.root / name, how, moved=False):
                    self.assertTrue(repository._directory_token_current())
                    with self.assertRaises(ChangePlanStorageError):
                        repository.health()
                self.assertEqual("healthy", repository.health()["status"])

    async def test_an_empty_store_stays_healthy(self):
        for path in self.root.rglob("*.json"):
            path.unlink()
        repository = self.opened()
        for _question in range(3):
            self.assertEqual("healthy", repository.health()["status"])
            self.assertEqual(0, repository.health()["total_plans"])

    async def test_a_healthy_store_with_unmoved_stamps_answers_from_its_index(self):
        """No listing and no record is read for it, whatever listed before."""

        async def nobody(_repository):
            pass

        for before in (nobody, *READERS):
            with self.subTest(before=before.__name__):
                repository, status = self.watched()
                self.assertEqual(("healthy", 2), status())
                await before(repository)

                def reads():
                    return (repository.index_rebuild_count,
                            repository.full_history_scan_count,
                            repository.records_deserialized)

                stamps, seen = repository._directory_token(), reads()
                with patch.object(os, "scandir", wraps=os.scandir) as listed:
                    for _question in range(5):
                        self.assertEqual(("healthy", 2), status())
                self.assertEqual(stamps, repository._directory_token())
                self.assertEqual(seen, reads())
                self.assertFalse({os.fspath(self.root / name) for name in FOLDERS} & {
                    os.fspath(call.args[0]) for call in listed.call_args_list})

    async def test_a_plan_in_both_folders_leaves_the_index_too(self):
        """The same function refuses it, so it too now keeps the index."""

        index = dict(self.repository._entries)
        double = self.root / OPERATIONAL / self.record.name
        shutil.copy(self.record, double)
        move_stamp(double.parent)
        for _question in range(3):
            with self.assertRaisesRegex(ChangePlanStorageError, "Ambiguous"):
                self.repository.health()
            self.assertEqual(index, self.repository._entries)
        double.unlink()
        self.assertEqual("healthy", self.repository.health()["status"])

    async def test_the_removal_of_older_records_removes_nothing(self):
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                repository = self.opened()
                before = starts._files(self.root)
                with unlisted(self.root / name, how):
                    with self.assertRaises(ChangePlanStorageError):
                        repository.retire_pre_fix_effect_records()
                self.assertEqual(before, starts._files(self.root))


class _ProductPass:
    async def product_pass(self, service, trigger="periodic"):
        await addon_restarts.F3SelfAddonRestartTests.product_pass(
            self, service, trigger)


@signed_reference_required
class HomeAssistantRestartTests(_ProductPass, core_restarts._RealGatewayFixture):
    """The restart of Home Assistant, judged by the shipped gateway."""

    restart_with_outage = core_restarts.RetiredOutageTests.restart_with_outage

    async def later(self, times):
        for _ in range(times):
            self.clock.advance(seconds=60)
            await self.product_pass(self.service)

    async def test_it_waits_for_the_folder_and_then_verifies(self):
        first = True
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                if not first:
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                first = False
                result, declaration = await self.restart_with_outage()
                self.entries = [self.started(20)]
                folder = self.service.repository.root / name
                index = dict(self.service.repository._entries)
                self.assertTrue(index)
                with unlisted(folder, how):
                    await self.later(6)
                    self.assertEqual(
                        "error", self.snapshot()["governance_storage_status"])
                    self.assertEqual(index, self.service.repository._entries)
                    self.assertFalse(self.child(declaration).terminal)
                    self.assertNotIn(
                        "verified", [item["status"] for item in self.checks])
                self.assertEqual("observing", self.state(result))
                await self.later(12)
                self.assertEqual("succeeded_verified", self.state(result))
                self.assertEqual(1, self.lifecycle.dispatch_count)
                self.assertEqual(1, self.child(declaration).dispatch_count)


class _OwnRestart(addon_restarts.F3SelfAddonRestartTests):
    """The fixture of Engineering's own restart, without its tests."""


for _name in dir(_OwnRestart):
    if _name.startswith("test_"):
        setattr(_OwnRestart, _name, None)


class OwnRestartTests(_OwnRestart):
    """Engineering's own restart, judged by the new process."""

    async def test_it_waits_for_the_folder_and_then_verifies(self):
        first = True
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                if not first:
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                first = False
                service, result = await self.restarted()
                await self.product_pass(service, "startup")
                self.lapse(service)
                index = dict(service.repository._entries)
                self.assertTrue(index)
                with unlisted(service.repository.root / name, how):
                    for _ in range(3):
                        await self.checked(service)
                    self.assertEqual(
                        "error", self.snapshot()["governance_storage_status"])
                    self.assertEqual(index, service.repository._entries)
                self.assertEqual("observing", self.task_state(service, result))
                for _ in range(3):
                    await self.checked(service)
                self.assertEqual("succeeded_verified", self.task_state(service, result))
                self.assertEqual([addon_restarts.SELF_POST], self.supervisor.posts)
                self.assertEqual(1, self.dispatch_count(service, result))


class _AddonRestart(addon_restarts.F3NativeAddonRestartStoreTests):
    """The fixture of another add-on's restart, without its tests."""


for _name in dir(_AddonRestart):
    if _name.startswith("test_"):
        setattr(_AddonRestart, _name, None)


class SentRestartTests(_AddonRestart):
    """The folder fails from the send on, also while the result is saved.

    The Supervisor acknowledges the restart and the add-on runs unchanged. The
    failure begins inside that send, so the check after it, the saving of the
    task and the plan and every later pass meet it.
    """

    async def applied(self, failure):
        """The tool's own reply to an apply; ``failure`` begins at the send."""

        self.plan = await self.grant(self.current, await self.planned())
        (self.plan_file,) = self.repository.root.rglob(
            f"{self.plan['plan_id']}.json")
        self.supervisor.at_send = failure
        reply = await self.reapplied()
        self.supervisor.at_send = lambda: None
        # The task is in a folder of its own, which can be listed.
        (task,) = (self.repository.root / "execution-tasks-v1").glob("*.json")
        self.task_file = task
        self.result = {"task_id": json.loads(task.read_bytes())["task_id"]}
        return reply

    async def reapplied(self):
        with patch.object(
            governance_tools, "GOVERNANCE", self.snapshot.governance):
            return json.loads(await governance_tools.apply_change_plan(
                self.plan["plan_id"], self.plan["plan_hash"]))

    def on_disk(self):
        """The states that the task's and the plan's own files hold."""

        (_only,) = self.task_file.parent.glob("*.json")
        return (json.loads(self.task_file.read_bytes())["state"],
                json.loads(self.plan_file.read_bytes())["status"])

    async def later(self, *, passes=1):
        for _ in range(passes):
            self.clock.advance(seconds=121)
            await self.current.f3_runtime.recover_once("periodic")

    async def assert_kept_while_it_lasts(self, *, passes):
        """No pass gets on, nothing is sent again and the task stays."""

        for _ in range(passes):
            with self.assertRaises(GovernanceError) as raised:
                await self.later()
            self.assertEqual(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR, raised.exception.code)
        self.assertIs(False, (await self.reapplied())["success"])
        with self.assertRaises(GovernanceError):
            await self.planned()
        self.assertEqual(("observing", "applying"), self.on_disk())
        self.assertEqual("observing", self.current.get_execution_task(
            self.result["task_id"])["state"])
        self.assert_one_send()

    async def assert_sent_and_not_saved(self, stack, folder, how):
        """The apply ends in the store's error, after the one send.

        The reply does not say that the restart was sent. The task does.
        """

        reply = await self.applied(
            lambda: stack.enter_context(unlisted(folder, how)))
        self.assertEqual(
            (False, "change_plan_storage_error", {}),
            (reply["success"], reply["error_code"], reply["details"]))
        self.assertEqual(
            [("pending", ["governance_storage"])],
            [(item["status"], item["mismatch_fields"]) for item in self.checks])
        self.assertEqual(("observing", "applying"), self.on_disk())
        self.assert_one_send()

    async def folder(self, name):
        """``name`` in a store where nothing was sent yet."""

        if self.supervisor.posts:
            await self.asyncTearDown()
            await self.asyncSetUp()
        return self.repository.root / name

    async def test_a_folder_that_comes_back_in_time_ends_verified(self):
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                folder = await self.folder(name)
                with ExitStack() as stack:
                    await self.assert_sent_and_not_saved(stack, folder, how)
                    await self.assert_kept_while_it_lasts(passes=3)
                await self.later()
                self.assertEqual(("succeeded_verified", "applied"), self.on_disk())
                self.assert_proven_with("healthy")
                self.assertEqual("succeeded_verified", (
                    await self.reapplied())["data"]["task_state"])
                self.assert_one_send()

    async def test_a_folder_that_stays_away_holds_back_the_review_too(self):
        """The window ends after 30 minutes; the review comes with the folder."""

        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                folder = await self.folder(name)
                with ExitStack() as stack:
                    await self.assert_sent_and_not_saved(stack, folder, how)
                    end = self.clock() + timedelta(minutes=30)
                    await self.assert_kept_while_it_lasts(passes=17)
                    self.assertGreater(self.clock(), end)
                await self.later()
                self.assertEqual("manual_review_required", self.on_disk()[0])
                (lock,) = self.current.f3_runtime.locks.records()
                self.assertEqual(
                    ("addon:core_vlc", True), (lock.key, lock.conflict_hold))
                self.assertIs(False, (await self.reapplied())["success"])
                await self.later(passes=3)
                self.assertEqual("manual_review_required", self.on_disk()[0])
                self.assert_one_send()

    async def test_unmoved_stamps_the_result_of_today(self):
        """With unmoved time stamps no step of a restart lists the folder.

        The filled index answers, the save works and the restart is verified.
        This result belongs to the store as it is now: it can change when the
        store treats a listing that failed for another reader differently.
        One send and one kept task must hold in any case.
        """

        for name, how in cases(OPENING, MIDDLE):
            with self.subTest(folder=name or "plans", how=how):
                folder = await self.folder(name)
                failed = FailedListing(folder, how)
                with ExitStack() as stack:
                    reply = await self.applied(lambda: stack.enter_context(
                        patch.object(os, "scandir", failed)))
                    await self.later(passes=3)
                    self.assert_one_send()
                    self.assertEqual(
                        ("succeeded_verified", "applied"), self.on_disk())
                self.assertEqual(0, failed.failed)
                self.assertIs(True, reply["success"], reply)
                self.assertIs(True, reply["data"]["provider_dispatch_occurred"])
                self.assertEqual("succeeded_verified", reply["data"]["task_state"])
                self.assert_proven_with("healthy")

    async def test_a_listing_that_failed_for_another_reader_holds_the_proof(self):
        """The fault begins after the send, and another reader meets it once.

        No time stamp moves between that failed listing and the check. Whether
        a save or a pass meets the fault too is not judged here.
        """

        for reader in READERS:
            for name, how in cases(OPENING, MIDDLE):
                with self.subTest(reader=reader.__name__,
                                  folder=name or "plans", how=how):
                    folder = await self.folder(name)
                    repository = self.current.repository
                    lifecycle = self.current.lifecycle_gateway
                    check, met = lifecycle.verify_addon_restart, []
                    with ExitStack() as stack:

                        async def checked(*args, **kwargs):
                            if not met:
                                stamps = repository._directory_token()
                                current = repository._directory_token_current()
                                index = set(repository._entries)
                                stack.enter_context(
                                    unlisted(folder, how, moved=False))
                                try:
                                    await reader(repository)
                                except (OSError, ChangePlanStorageError) as exc:
                                    met.append((type(exc), current, index))
                                result = await check(*args, **kwargs)
                                met.append(stamps == repository._directory_token())
                                return result
                            return await check(*args, **kwargs)

                        lifecycle.verify_addon_restart = checked
                        await self.applied(lambda: None)
                        # The case itself: a failed listing, a filled index that
                        # was current, and time stamps that did not move.
                        (_error, current, index), unmoved = met
                        self.assertEqual((True, True), (current, unmoved))
                        self.assertTrue(index)
                        for _pass in range(4):
                            self.assertEqual(
                                {("pending", ("governance_storage",))},
                                {(item["status"], tuple(item["mismatch_fields"]))
                                 for item in self.checks})
                            self.assertEqual("error", self.store_status())
                            self.assertEqual(index, set(repository._entries))
                            self.assertEqual("observing", self.on_disk()[0])
                            self.assert_one_send()
                            with suppress(GovernanceError):
                                await self.later()
                    await self.later()
                    self.assertEqual(
                        ("succeeded_verified", "applied"), self.on_disk())
                    self.assert_proven_with("healthy")
                    self.assert_one_send()


class StartTests(starts.DamagedRecordStartTests):
    """A real start of the server beside such a folder."""


for _name in dir(StartTests):
    if _name.startswith("test_"):
        setattr(StartTests, _name, None)


class PlanFolderStartTests(StartTests):
    NOTIFY = {"approval_notification_service": "notify.mobile_app_fixture"}

    async def test_a_start_is_restricted_as_for_a_failed_stat(self):
        """Both open in restricted mode and change nothing in the store.

        The code differs, as before: the start's survey of the records meets
        a refused listing first, and reports it for the whole folder.
        """

        await self.old_records()
        await self.finished_and_sent()
        for name, how in cases():
            folder = self.root / name
            for code, failed in (
                (starts.PLAN, without_stat(folder)),
                (starts.TASK, unlisted(folder, how)),
            ):
                with self.subTest(folder=name or "plans", how=how, code=code):
                    before = starts._files(self.root)
                    await self.restricted_start(code, None, {}, failed)
                    # Nothing was removed, the aged records included.
                    self.assertEqual(before, starts._files(self.root))
        await self.assert_the_next_good_start_removes_them()

    @contextmanager
    def after_the_recovery_pass(self, failed):
        """``failed`` begins when the start's recovery pass has ended well."""

        real, entered = application._run_f3_recovery_pass, []

        async def then_fails(*args, **kwargs):
            await real(*args, **kwargs)
            if not entered:
                self.assertIsNotNone(application.GOVERNANCE.service)
                failed.__enter__()
                entered.append(True)

        try:
            with patch.object(application, "_run_f3_recovery_pass", then_fails):
                yield
        finally:
            if entered:
                failed.__exit__(None, None, None)

    async def start_ends(self, failed):
        """The error that ended the start; no listener was opened."""

        with (
            self.after_the_recovery_pass(failed),
            patch.object(
                application, "create_mcp_listener",
                side_effect=AssertionError("a listener was opened"),
            ) as listener,
            self.assertRaises(ChangePlanStorageError) as raised,
        ):
            await self.served(**self.NOTIFY)
        listener.assert_not_called()
        self.assertEqual([], [item for item in self.ha_requests
                              if not item.startswith("GET ")])
        return type(raised.exception), storage_refusal_code(raised.exception)

    async def test_a_folder_refused_before_the_notifications_ends_the_start(self):
        """As for a failed stat; the next start opens in restricted mode."""

        await self.finished_and_sent()
        for name, how in cases():
            with self.subTest(folder=name or "plans", how=how):
                folder = self.root / name
                by_stat = await self.start_ends(without_stat(folder))
                by_listing = await self.start_ends(unlisted(folder, how))
                self.assertEqual((ChangePlanStorageError, starts.PLAN), by_stat)
                self.assertEqual(by_stat, by_listing)
                await self.restricted_start(
                    starts.TASK, None, self.NOTIFY, unlisted(folder, how))

    async def test_an_empty_store_ends_the_start_the_same_way(self):
        """No plan is stored, so a passing error is enough."""

        for name, how in cases(OPENING, MIDDLE):
            with self.subTest(folder=name or "plans", how=how):
                folder = self.root / name
                self.assertEqual(
                    await self.start_ends(without_stat(folder)),
                    await self.start_ends(unlisted(folder, how, moved=False)),
                )


def tearDownModule():
    """The starts here leave the same process-wide state as the module's."""

    starts.tearDownModule()
