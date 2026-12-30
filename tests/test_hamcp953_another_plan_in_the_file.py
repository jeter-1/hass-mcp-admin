"""HAMCP-953: the file of one change holds the record of another change.

``read_for_inspection`` returned such a record, and three places in the
running server acted on it: a recovery pass saved it over the other change's
own file, a step was sent on the other change's approval, and an unsent step
was ended on the other change's expiry. Now both stores refuse it, and only
the callers that show a stored record ask for it.

Here P1 is the change whose file is replaced, and P2 the change whose record
is put there. Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

import copy
from datetime import timedelta
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_hamcp777_server_starts as served  # noqa: E402
from tests import test_hamcp777_set_aside_records as stores  # noqa: E402
from tests import test_hamcp777_unproven_locks as unproven  # noqa: E402
from tests import test_hamcp797_never_sent as never  # noqa: E402
from tests import test_hamcp878_records_a_lock_needs as needed  # noqa: E402
from tests import test_hamcp937_stop_until_restart as running  # noqa: E402

from ha_mcp_engineering import application  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
    ChangePlanStorageError,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)

ADMIN = "home_assistant_admin_ingress:fixture"
MISMATCH = "stored_identifier_mismatch"
REFUSED = "identity is not its file name"
RETRY_WINDOW = timedelta(
    seconds=f3_runtime.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS)


def everything(root):
    """Every file below ``root``, by its place."""

    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(Path(root).rglob("*")) if path.is_file()
    }


def set_status(path, status):
    value = json.loads(path.read_text(encoding="utf-8"))
    value["status"] = status
    path.write_text(json.dumps(value), encoding="utf-8")


def in_memory(tasks):
    """The notes, the lost records and the index of a store, as they are."""

    return {name: copy.deepcopy(getattr(tasks, name)) for name in (
        "_unusable", "_lost", "_unmoved", "_counted", "corruption_count",
        "_entries", "_ordered_keys", "_nonterminal_ids", "_nonterminal_keys",
        "_task_by_plan", "_task_by_idempotency", "_indexed_names",
        "_passed_over", "generation", "quarantine_generation",
        "_observed_directory_token",
    )}


class StoreReadTests(stores.StoreCase):
    def assert_refused(self, read, error):
        before = everything(self.root)
        with self.assertRaisesRegex(error, REFUSED) as caught:
            read()
        self.assertEqual(before, everything(self.root))
        return caught.exception

    def test_a_plan(self):
        named, other = self.plan(), self.plan()
        plans = ChangePlanRepository(self.root)
        for allowed in (False, True):
            self.assertEqual(named, plans.read_for_inspection(
                named, allow_identity_mismatch=allowed).plan_id)
        self.plan_file(named).write_bytes(self.plan_file(other).read_bytes())
        before = everything(self.root)
        refused = self.assert_refused(
            lambda: plans.read_for_inspection(named), ChangePlanStorageError)
        # The file itself is no usable record of this plan (HAMCP-937).
        self.assertIs(True, refused.file_refused)
        self.assertEqual(other, plans.read_for_inspection(
            named, allow_identity_mismatch=True).plan_id)
        self.assertEqual(other, plans.read_for_inspection(other).plan_id)
        self.assertEqual((), plans.unusable_plan_ids())
        self.assertEqual(before, everything(self.root))
        # A file that goes away during the read is a missing record.
        with patch.object(plans, "_load", return_value=None):
            self.assertIsNone(plans.read_for_inspection(named))

    def test_a_task(self):
        """The name of a task file holds the plan's id and the task's id."""

        for differs in ("plan", "task", "both"):
            with self.subTest(differs=differs):
                tasks = ExecutionTaskRepository(self.root)
                named, other = self.task(tasks), self.task(tasks)
                for allowed in (False, True):
                    self.assertEqual(named.task_id, tasks.read_for_inspection(
                        named.task_id, allow_identity_mismatch=allowed).task_id)
                self.assertLessEqual({named.task_id, other.task_id}, {
                    task.task_id for task in tasks.list_nonterminal()})
                # The damage comes while this store runs.
                asked, held = named.task_id, named
                if differs == "both":
                    self.task_file(named).write_bytes(
                        self.task_file(other).read_bytes())
                    held = other
                elif differs == "task":
                    asked = stores.uuid.uuid4().hex
                    self.task_file(named).rename(
                        self.tasks_root / f"{named.plan_id}.{asked}.json")
                else:
                    self.task_file(named).rename(
                        self.tasks_root
                        / f"{stores.uuid.uuid4().hex}.{asked}.json")
                before, known = everything(self.root), in_memory(tasks)
                self.assert_refused(
                    lambda: tasks.read_for_inspection(asked),
                    ExecutionTaskStorageError)
                shown = tasks.read_for_inspection(
                    asked, allow_identity_mismatch=True)
                self.assertEqual(
                    (held.plan_id, held.task_id), (shown.plan_id, shown.task_id))
                self.assertEqual(known, in_memory(tasks))
                self.assertEqual(before, everything(self.root))


class RunningServerTests(running._RunningServer):
    """Two changes were sent and are not yet confirmed; P1 is the first."""

    async def under_way(self, status=None):
        self.first = await self.change("synthetic_first")
        await self.cut_off_after_the_send(self.first)
        self.second = await self.create_hvac_plan()
        await self.cut_off_after_the_send(self.second)
        self.new = await self.approved("synthetic_new")
        self.other = await self.approved("synthetic_other")
        self.mine = self.file(self.first["plan_id"])
        self.others = self.file(self.other["plan_id"])
        if status is not None:
            set_status(self.others, status)

    def put_the_other_plan_there(self):
        self.mine.write_bytes(self.others.read_bytes())
        return self.others.read_bytes()

    async def test_a_pass_does_not_save_over_the_other_plan(self):
        for status in ("applying", "failed"):
            with self.subTest(status=status):
                await self.asyncTearDown()
                await self.asyncSetUp()
                await self.under_way(status)
                record, sent = self.put_the_other_plan_there(), self.sent()
                for _ in range(3):
                    await self.look()
                    self.assertEqual(record, self.others.read_bytes())
                    self.assertEqual(record, self.mine.read_bytes())
                    self.assertIn(
                        "recovery_pass", self.runtime._readiness_faults)
                    self.assertFalse(
                        self.runtime.readiness_state()["execution_ready"])
                self.assertEqual(sent, self.sent())
                with self.assertRaises(GovernanceError):
                    await self.apply(self.new)
                self.assertEqual(sent, self.sent())

    async def test_with_its_own_record_the_pass_goes_on(self):
        await self.under_way("failed")
        record = self.others.read_bytes()
        for _ in range(4):
            await self.look()
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        self.assertEqual("succeeded_verified", self.task(self.first).state.value)
        self.assertEqual("succeeded_verified", self.task(self.second).state.value)
        self.assertEqual(record, self.others.read_bytes())
        self.assertEqual(
            "succeeded_verified", (await self.apply(self.new))["task_state"])

    async def test_health_names_the_change_when_it_is_asked(self):
        await self.under_way("failed")
        record = self.put_the_other_plan_there()
        await self.look()
        # The refused read of the pass itself notes nothing.
        self.assertEqual((), self.repository.unusable_plan_ids())
        named = [{
            "kind": "change_plan", "id": self.first["plan_id"],
            "state": "unusable"}]
        for health in (
            self.service.health_summary(),
            await self.service.async_health_summary(),
        ):
            self.assertEqual(named, health["damaged_records"])
            self.assertEqual("degraded", health["status"])
        self.assertEqual(record, self.mine.read_bytes())
        self.assertEqual(record, self.others.read_bytes())

    async def test_nothing_is_sent_on_the_approval_of_another_plan(self):
        """The file is changed at the last check before the send."""

        other = await self.approved("synthetic_other")
        record = self.file(other["plan_id"]).read_bytes()
        guarded = f3_runtime._DispatchDeadlineRepository
        commit = guarded.commit_dispatch_intent
        for replaced in (True, False):
            with self.subTest(replaced=replaced):
                created = await self.approved(f"synthetic_{replaced}".lower())
                path, before = self.file(created["plan_id"]), self.sent()

                def last_check(repository, task_id, **options):
                    own = path.read_bytes()
                    if replaced:
                        path.write_bytes(record)
                    try:
                        return commit(repository, task_id, **options)
                    finally:
                        path.write_bytes(own)

                with patch.object(guarded, "commit_dispatch_intent", last_check):
                    if replaced:
                        with self.assertRaises(GovernanceError) as refused:
                            await self.apply(created)
                        self.assertEqual(
                            ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                            refused.exception.code)
                    else:
                        self.assertEqual(
                            "succeeded_verified",
                            (await self.apply(created))["task_state"])
                child = self.child(created, 0)
                self.assertEqual(replaced, child.dispatch_intent is None)
                self.assertEqual(
                    int(not replaced), len(self.sent()) - len(before))
                # P1 goes on when its file holds its own record again.
                for _ in range(8):
                    await self.look()
                self.assertEqual(1, len(self.sent()) - len(before))
                self.assertEqual(
                    "succeeded_verified", self.task(created).state.value)

    async def test_the_write_itself_compares_the_two_ids(self):
        """A reader that still returns the other plan: nothing is saved."""

        other = await self.approved("synthetic_other")
        created = await self.change("synthetic_first")
        await self.killed(created, after="send")
        set_status(self.file(other["plan_id"]), "applying")
        task_id = self.task(created).task_id
        self.assertEqual([], self.task(created).provider_attempts)
        real = self.repository.read_for_inspection
        found = real(other["plan_id"])
        self.assertIs(PlanStatus.APPLYING, found.status)
        before = everything(self.root / "plans")
        with patch.object(
            self.service.repository, "read_for_inspection",
            lambda *_args, **_options: copy.deepcopy(found),
        ):
            with self.assertRaisesRegex(ChangePlanStorageError, REFUSED):
                self.runtime._publish_task_intents(task_id, skip_locked=False)
        self.assertEqual(before, everything(self.root / "plans"))
        # With the real reader the same call makes the send public.
        self.assertTrue(
            self.runtime._publish_task_intents(task_id, skip_locked=False))
        self.assertEqual(1, len(self.task(created).provider_attempts))
        self.assertIs(
            PlanStatus.VERIFICATION_REQUIRED, real(created["plan_id"]).status)
        self.assertIs(PlanStatus.APPLYING, real(other["plan_id"]).status)

    async def two_finished_changes(self):
        """The plan and task file of each, by the ids of the change."""

        found = []
        for name in ("synthetic_one", "synthetic_two"):
            created = await self.approved(name)
            await self.apply(created)
            task_id = self.task(created).task_id
            found.append((created["plan_id"], task_id))
        return found

    def paths(self, plan_id, task_id):
        (task,) = (self.root / "plans").rglob(f"{plan_id}.{task_id}.json")
        return self.file(plan_id), task

    async def test_the_record_is_still_shown_with_its_mismatch(self):
        one, two = await self.two_finished_changes()
        for kind, record_id, path, other in zip(
            ("change_plan", "execution_task"), one,
            self.paths(*one), self.paths(*two),
        ):
            with self.subTest(kind=kind):
                own = path.read_bytes()
                path.write_bytes(other.read_bytes())
                before = everything(self.root / "plans")
                view = self.service.inspect_governance_record(
                    record_kind=kind, record_id=record_id)
                self.assertIs(True, view["readable"])
                self.assertEqual(record_id, view["record_id"])
                self.assertEqual(MISMATCH, view["stored_identity"])
                self.assertIs(False, view["acknowledgeable"])
                # An acknowledgement from before HAMCP-304 is still compared.
                self.assertIs(
                    kind == "change_plan",
                    self.service._pre_hamcp304_fingerprint(kind, record_id)
                    is not None)
                self.assertEqual(before, everything(self.root / "plans"))
                path.write_bytes(own)
                self.assertNotEqual(
                    MISMATCH, self.service.inspect_governance_record(
                        record_kind=kind, record_id=record_id)["stored_identity"])

    async def test_an_id_of_the_other_kind_gets_the_same_answer(self):
        one, two = await self.two_finished_changes()

        def answer(kind, record_id):
            return self.service.acknowledge_governance_record(
                record_kind=kind, record_id=record_id, action="acknowledge",
                classification="historical_record",
                reason="Synthetic reason", record_fingerprint="0" * 64,
                principal=ADMIN)["refusal_reason"]

        for asked, record_id, path, other in zip(
            ("execution_task", "change_plan"), one,
            self.paths(*one), self.paths(*two),
        ):
            with self.subTest(asked=asked):
                self.assertEqual(
                    "record_kind_mismatch", answer(asked, record_id))
                path.write_bytes(other.read_bytes())
                self.assertEqual(
                    "record_kind_mismatch", answer(asked, record_id))
                self.assertEqual("record_not_found", answer(asked, "0" * 32))


class UnsentStepTests(never._OneStep):
    """P1 stopped before its send, with its locks; then its task is lost."""

    async def stopped_beside_an_older_plan(self):
        older = await self._script_plan()
        await self.approve(older)
        self.record = self.plan_path(older["plan_id"]).read_bytes()
        self.older_ends = self.expiry(older["plan_id"]) + RETRY_WINDOW
        self.clock[0] += timedelta(minutes=6)
        self.plan_id, self.task_id, self.child_id = await self.stopped("script")
        self.own_ends = self.expiry(self.plan_id) + RETRY_WINDOW

    def expiry(self, plan_id):
        return f3_runtime._dispatch_authority_expiry(self.service._load(plan_id))

    async def test_the_expiry_of_another_plan_does_not_end_it(self):
        for replaced in (True, False):
            with self.subTest(replaced=replaced):
                await self.asyncTearDown()
                await self.asyncSetUp()
                await self.stopped_beside_an_older_plan()
                self.remove(self.plan_id, self.task_id, "task")
                path = self.plan_path(self.plan_id)
                if replaced:
                    path.write_bytes(self.record)
                rows, stored = self.rows(self.child_id), path.read_bytes()
                self.assertTrue(rows)
                # P2 has ended, and so has the claim of P1's step; P1 has not.
                self.clock[0] = max(
                    self.older_ends, self.clock[0] + timedelta(seconds=230)
                ) + timedelta(seconds=1)
                for _ in range(2):
                    self.assertLess(self.clock[0], self.own_ends)
                    if replaced:
                        with self.assertRaises(GovernanceError):
                            await self.runtime.recover_once("periodic")
                    else:
                        await self.runtime.recover_once("periodic")
                    self.clock[0] += timedelta(seconds=1)
                child = self.runtime.children.get(self.child_id)
                self.assertFalse(child.terminal)
                self.assertEqual(rows, self.rows(self.child_id))
                self.assertEqual(stored, path.read_bytes())
                self.assertEqual(
                    replaced, "recovery_pass" in self.runtime._readiness_faults)
                if not replaced:
                    # Its own expiry ends it, and its locks are free again.
                    self.clock[0] = self.own_ends + timedelta(seconds=1)
                    for _ in range(3):
                        await self.runtime.recover_once("periodic")
                        self.clock[0] += timedelta(seconds=301)
                    self.assert_ended(self.child_id)

    async def test_a_misnamed_file_is_neither_there_nor_gone(self):
        await self.stopped_beside_an_older_plan()
        declaration = self.runtime.children.declaration(self.child_id)
        ask = self.runtime._missing_sources
        self.assertEqual(frozenset(), ask(declaration))

        path = self.plan_path(self.plan_id)
        own = path.read_bytes()
        path.write_bytes(self.record)
        with self.assertRaises(GovernanceError) as refused:
            ask(declaration)
        self.assertEqual(
            ErrorCode.CHANGE_PLAN_STORAGE_ERROR, refused.exception.code)
        path.write_bytes(own)

        path = self.service.task_repository._path(self.task_id)
        path.rename(path.with_name(f"{'e' * 32}.{self.task_id}.json"))
        with self.assertRaises(GovernanceError) as refused:
            ask(declaration)
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code)


class RealStartTests(served.OneDamagedRecordTests):
    """The real server; the sent change P1, the finished change P2."""

    test_a_sent_change = test_a_finished_change = None

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mine = self.path_of("sent", "plan")
        self.others = self.path_of("finished", "plan")

    def put_the_other_plan_there(self):
        self.mine.write_bytes(self.others.read_bytes())

    async def off_probe(self):
        """The server answers, and governed changes are off."""

        status, body = await self.ready()
        self.assertEqual(
            (200, "ready_f3_execution_unavailable"), (status, body["status"]))
        self.assertIs(True, body["accepting_mcp_requests"])
        self.assertIs(False, body["f3_execution_ready"])
        self.assertIsNone(application.GOVERNANCE.service)
        return application.GOVERNANCE.storage_error

    def assert_untouched(self, stored, locks):
        self.assertEqual(stored, self.records())
        self.assertEqual(locks, self.lock_rows())
        self.assertEqual(
            [], [item for item in self.ha_requests
                 if not item.startswith("GET ")])

    async def test_the_change_is_set_aside(self):
        self.put_the_other_plan_there()
        stored, locks = self.records(), self.lock_rows()
        self.assertTrue(locks)
        for start in range(served.STARTS):
            with self.subTest(start=start + 1):
                self.assertEqual("pending", await self.served(self.open_probe))
                self.assert_named("sent", "plan")
                self.assert_untouched(stored, locks)

    async def test_its_locks_are_not_proven(self):
        self.put_the_other_plan_there()
        # Without its manifest nothing says which locks P1 needs.
        self.lose_manifest(self.sent_task)
        stored, locks = self.records(), self.lock_rows()
        for start in range(served.STARTS):
            with self.subTest(start=start + 1):
                self.assertEqual(
                    "execution_task_storage_error",
                    await self.served(self.off_probe))
                self.assert_untouched(stored, locks)

    async def test_the_file_changes_between_the_survey_and_the_first_pass(self):
        recovery = application._run_f3_recovery_pass
        for status in ("applying", "failed"):
            with self.subTest(status=status):
                self.restore()
                set_status(self.others, status)
                expected, locks, seen = {}, self.lock_rows(), []

                async def first_pass(trigger, **options):
                    if not seen:
                        seen.append(trigger)
                        # The survey found nothing wrong.
                        self.assertEqual(
                            frozenset(), application.GOVERNANCE.service
                            .repository.set_aside.plan_ids)
                        self.put_the_other_plan_there()
                        expected.update(self.records())
                    return await recovery(trigger, **options)

                with patch.object(
                    application, "_run_f3_recovery_pass", first_pass
                ):
                    self.assertEqual(
                        "change_plan_storage_error",
                        await self.served(self.off_probe))
                self.assertEqual(["startup"], seen)
                self.assert_untouched(expected, locks)
                # The next start finds it, and sets P1 aside.
                await self.served(self.open_probe)
                self.assert_named("sent", "plan")
                self.assert_untouched(expected, locks)


class LeftBehindTests(unittest.TestCase):
    """Two modules that start the real server end without its settings."""

    def test_each_module_resets_the_process(self):
        from ha_mcp_engineering import secret_set

        for module in (unproven, needed):
            with self.subTest(module=module.__name__):
                application.GOVERNANCE.storage_error = "synthetic"
                with patch.object(secret_set, "reset") as reset:
                    module.tearDownModule()
                self.assertIsNone(application.GOVERNANCE.storage_error)
                reset.assert_called_once_with()


def tearDownModule():
    served.starts.tearDownModule()


if __name__ == "__main__":
    unittest.main()
