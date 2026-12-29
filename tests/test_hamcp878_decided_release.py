"""HAMCP-878/777: the older release of a hold says when it is not confirmed.

The administrator's release after a verified readback is decided, and stored,
before the lock goes. When the lock file then cannot be written or read, the
action ended in a bare server error, and the owed release was counted only at a
later pass. Now the page says what is known: the release is decided, the lock
is not confirmed as gone, and the server goes on by itself.

Every failure of the disk here is synthetic.
"""

from __future__ import annotations

from datetime import datetime
import errno
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from tests import test_hamcp777_release_is_stored as stored
from tests import test_hamcp797_release_audit as audit
from tests import test_hamcp878_release_page as pages
from tests.approval_identity_support import admin_verifier
from tests.hamcp878_fixtures import (
    DAMAGED, GONE, MIDDLE, OPENING, FailedListing)

from ha_mcp_engineering.approval_web import create_approval_application
from ha_mcp_engineering.errors import ErrorCode
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.governance.storage import ChangePlanStorageError
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError

ACTION = "release_hold_after_verified_resolution"
DECIDED = "hold_release_decided"
RELEASED = "hold_released_after_verified_resolution"
STORAGE = stored.LockStorageError
OTHER_ID = "0123456789abcdef" * 2


class _Decided(stored._Stored):
    async def ready(self):
        declaration = await self.held()
        self.readback_verifies()
        self.assertEqual([False], self.owed())
        return declaration

    def owed(self):
        """For each counted step: whether something is owed right now."""

        children, now = self.runtime.children, self.service.now()
        due = []
        for name in children.terminal_obligation_names():
            entry = children.terminal_obligation(name)
            times = [entry[duty]["next_eligible_at"] for duty in ("audit", "lock")]
            due.append(any(
                item and datetime.fromisoformat(item) <= now for item in times))
        return due

    def facts(self, declaration):
        return self.runtime.children.runtime(declaration["child_id"])

    def entries(self, event):
        lines = Path(self.service.audit.path).read_text(encoding="utf-8").splitlines()
        return [item for item in map(json.loads, lines) if item.get("event") == event]

    def actions(self):
        """The audited outcome of each action of an administrator."""

        return [
            item["outcome"]
            for item in self.entries("f3_private_reconciliation_action")]

    def assert_decided(self, declaration):
        """Stored and owed; nothing says that the lock was released."""

        facts = self.facts(declaration)
        self.assertEqual(
            audit.ADMIN, facts["hold_release_authority"]["reason_code"])
        self.assertTrue(facts["selective_hold_tokens"])
        self.assertNotIn(
            facts["reconciliation_result"], {RELEASED, "hold_release_finalized"})
        self.assertEqual([], self.reasons())
        self.assertEqual([DECIDED], self.actions())
        self.assertEqual(1, len(self.entries(DECIDED)))
        self.assertEqual([True], self.owed())

    async def finished(self, declaration):
        self.clock.advance(hours=1)
        await self.sweeps(2)
        self.assert_finished(declaration, audit.ADMIN)
        self.assertEqual([audit.ADMIN], self.reasons())
        self.assertEqual([], self.owed())


class DecidedReleaseTests(_Decided):
    async def test_a_lock_file_that_cannot_be_written(self):
        for how in stored.FAILURES:
            with self.subTest(how=how):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.ready()
                with stored.writes_fail(self.runtime.locks, how):
                    answer = await self.release(self.runtime, declaration)
                self.assertEqual(
                    {"status": DECIDED, "child_id": declaration["child_id"]}, answer)
                self.assert_decided(declaration)
                self.assertEqual(
                    how == stored.FAILURES[0], bool(self.rows()))
                await self.finished(declaration)

    async def test_the_rows_are_gone_but_not_confirmed(self):
        """Only the second write fails, the one that confirms the release."""

        declaration = await self.ready()
        with patch.object(
            self.runtime.locks, "confirm_written", side_effect=STORAGE("synthetic")
        ):
            answer = await self.release(self.runtime, declaration)
        self.assertEqual(DECIDED, answer["status"])
        self.assertEqual([], self.rows())
        self.assert_decided(declaration)
        await self.finished(declaration)

    async def test_a_lock_file_that_is_gone_confirms_nothing(self):
        declaration = await self.ready()
        runtime, let_go = self.runtime, self.runtime._release_decided_hold
        old = self.lock_file().read_bytes()

        def lost(*arguments):
            let_go(*arguments)
            self.lock_file().unlink()

        with patch.object(runtime, "_release_decided_hold", lost):
            answer = await self.release(runtime, declaration)
        self.assertEqual(DECIDED, answer["status"])
        self.assertFalse(self.lock_file().exists())
        self.assert_decided(declaration)
        # The older file comes back with the row in it: released once more.
        self.lock_file().write_bytes(old)
        self.assertTrue(self.rows())
        await self.finished(declaration)

    async def test_a_lock_file_that_stays_unreadable_after_the_decision(self):
        """Counted by the first pass that can read it; released once."""

        declaration = await self.ready()
        locks, let_go = self.runtime.locks, self.runtime._release_decided_hold
        rows, broken = self.rows(), [False]
        read = locks._read_state

        def lost(*arguments):
            broken[0] = True
            return let_go(*arguments)

        def reading(*arguments, **options):
            if broken[0]:
                raise STORAGE("synthetic")
            return read(*arguments, **options)

        with patch.object(locks, "_read_state", reading), patch.object(
            self.runtime, "_release_decided_hold", lost
        ):
            answer = await self.release(self.runtime, declaration)
            self.assertEqual(DECIDED, answer["status"])
            self.assertTrue(broken[0])
            for _ in range(3):
                self.clock.advance(minutes=20)
                try:
                    await self.runtime.recover_once("periodic")
                except stored.DurableLockError:
                    pass
            self.assertEqual([], self.reasons())
            self.assertEqual(
                audit.ADMIN,
                self.facts(declaration)["hold_release_authority"]["reason_code"])
            self.assertTrue(self.facts(declaration)["selective_hold_tokens"])
        self.assertEqual(rows, self.rows())
        self.assertEqual(1, len(self.entries(DECIDED)))
        await self.finished(declaration)

    def damaged_after_the_decision(self, damaged):
        """The lock file breaks once the decision is stored."""

        let_go = self.runtime._release_decided_hold

        def lost(*arguments):
            self.lock_file().write_bytes(damaged)
            return let_go(*arguments)

        return patch.object(self.runtime, "_release_decided_hold", lost)

    async def test_a_lock_file_that_is_damaged_after_the_decision(self):
        for name, damaged in DAMAGED.items():
            with self.subTest(damage=name):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.ready()
                good, rows = self.lock_file().read_bytes(), self.rows()
                with self.damaged_after_the_decision(damaged):
                    answer = await self.release(self.runtime, declaration)
                self.assertEqual(
                    {"status": DECIDED, "child_id": declaration["child_id"]}, answer)
                self.assertEqual(damaged, self.lock_file().read_bytes())
                facts = self.facts(declaration)
                self.assertEqual(
                    audit.ADMIN, facts["hold_release_authority"]["reason_code"])
                self.assertTrue(facts["selective_hold_tokens"])
                self.assertEqual([DECIDED], self.actions())
                self.assertEqual(1, len(self.entries(DECIDED)))
                self.assertEqual([], self.reasons())
                self.clock.advance(minutes=20)
                with self.assertRaises(stored.DurableLockError):
                    await self.runtime.recover_once("periodic")
                self.assertEqual([], self.reasons())
                self.lock_file().write_bytes(good)
                self.assertEqual(rows, self.rows())
                await self.finished(declaration)

    async def test_a_second_press_decides_nothing_again(self):
        declaration = await self.ready()
        with stored.writes_fail(self.runtime.locks, stored.FAILURES[0]):
            await self.release(self.runtime, declaration)
            before = self.facts(declaration)
            with self.assertRaises(audit.GovernanceError):
                await self.release(self.runtime, declaration)
        self.assertEqual(before, self.facts(declaration))
        self.assert_decided(declaration)
        await self.finished(declaration)

    async def test_an_error_before_the_decision_is_not_a_decision(self):
        declaration = await self.ready()
        before, rows = self.facts(declaration), self.rows()
        with patch.object(
            self.runtime.locks, "records", side_effect=STORAGE("synthetic")
        ):
            with self.assertRaises(STORAGE):
                await self.release(self.runtime, declaration)
        self.assertEqual(before, self.facts(declaration))
        self.assertEqual(rows, self.rows())
        self.assertEqual([False], self.owed())

    async def test_a_confirmed_release_is_said_as_before(self):
        declaration = await self.ready()
        answer = await self.release(self.runtime, declaration)
        self.assertEqual(RELEASED, answer["status"])
        self.assertEqual([RELEASED], self.actions())
        self.assert_finished(declaration, audit.ADMIN)
        self.assertEqual([False], self.owed())


class _Changed(_Decided):
    """A stored record is no longer the one that this step names."""

    async def ready(self):
        declaration = await super().ready()
        self.asked = []
        verified = self.lifecycle.verify_reload

        async def counted(target):
            self.asked.append(target)
            return await verified(target)

        self.lifecycle.verify_reload = counted
        return declaration

    def record_files(self, declaration):
        plan_id, task_id = declaration["plan_id"], declaration["public_task_id"]
        plans, tasks = self.service.repository, self.service.task_repository
        (plan,) = (path for path in (
            plans.root / f"{plan_id}.json", plans.operational_root / f"{plan_id}.json"
        ) if path.exists())
        return {"plan": plan, "task": tasks.root / f"{plan_id}.{task_id}.json"}

    def changes(self, declaration):
        """By name: the file, and valid other content for it."""

        files = self.record_files(declaration)
        task = files["task"].read_text()
        plan = json.loads(files["plan"].read_text())
        return {
            "the task of a changed plan": (files["task"], task.replace(
                json.loads(task)["plan_hash"], "e" * 64)),
            "a changed plan": (files["plan"], json.dumps(
                {**plan, "expires_at": "2031-01-01T00:00:00+00:00"})),
        }

    # A real second file is found by the ordinary read of the store itself.
    STORE_ALREADY_REFUSES = {
        "the plan in both folders": ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
        "a second file, another plan": ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
    }

    def other_names(self, declaration):
        """By name: a place beside the good records, and what to put there."""

        files = self.record_files(declaration)
        plan, task = declaration["plan_id"], declaration["public_task_id"]
        plans, tasks = self.service.repository, self.service.task_repository
        other_folder, = {plans.root, plans.operational_root} - {files["plan"].parent}

        def copy(path):
            path.write_bytes(files[
                "plan" if path.parent == other_folder else "task"].read_bytes())

        link, away = other_folder / f"{plan}.json", tasks.quarantine
        return {
            "the plan in both folders": (link, copy),
            "a link to nowhere": (link, lambda path: path.symlink_to("gone.json")),
            "a link to itself": (link, lambda path: path.symlink_to(link.name)),
            "a copy of the task": (away / f"{plan}.{task}.7.corrupt", copy),
            "a copy, another task": (away / f"{plan}.{OTHER_ID}.7.corrupt", copy),
            "a copy, another plan": (away / f"{OTHER_ID}.{task}.7.corrupt", copy),
            "a second task": (tasks.root / f"{plan}.{OTHER_ID}.json", copy),
            "a second file, another plan": (
                tasks.root / f"{OTHER_ID}.{task}.json", copy),
        }

    def assert_nothing_happened(self, declaration, before):
        self.assertEqual([], self.asked)
        self.assertEqual(before, (self.facts(declaration), self.rows()))
        self.assertIsNone(before[0]["hold_release_authority"])
        self.assertEqual([], self.reasons())
        self.assertEqual([], self.actions())
        self.assertEqual([], self.entries(DECIDED))
        self.assertEqual([], self.entries(RELEASED))


class ChangedRecordTests(_Changed):
    async def test_a_record_that_is_not_the_declared_one(self):
        declaration = await self.ready()
        before = self.facts(declaration), self.rows()
        for name, (path, text) in self.changes(declaration).items():
            data = path.read_bytes()
            with self.subTest(name):
                path.write_text(text)
                try:
                    with self.assertRaises(audit.GovernanceError) as caught:
                        await self.release(self.runtime, declaration)
                    # The ordinary read of a plan already finds this change.
                    self.assertEqual(
                        ErrorCode.POLICY_SNAPSHOT_MISMATCH
                        if name == "a changed plan"
                        else ErrorCode.EXECUTION_TASK_INVALID_STATE,
                        caught.exception.code)
                    self.assert_nothing_happened(declaration, before)
                finally:
                    path.write_bytes(data)
        answer = await self.release(self.runtime, declaration)
        self.assertEqual(RELEASED, answer["status"])
        self.assertEqual(1, len(self.asked))
        self.assert_finished(declaration, audit.ADMIN)

    async def test_a_plan_that_changes_after_the_ordinary_read(self):
        declaration = await self.ready()
        before = self.facts(declaration), self.rows()
        path, text = self.changes(declaration)["a changed plan"]
        data, load = path.read_bytes(), self.service._load_for_projection

        def load_then_change(plan_id):
            plan = load(plan_id)
            path.write_text(text)
            return plan

        with patch.object(self.service, "_load_for_projection", load_then_change):
            with self.assertRaises(audit.GovernanceError) as caught:
                await self.release(self.runtime, declaration)
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_INVALID_STATE, caught.exception.code)
        self.assert_nothing_happened(declaration, before)
        path.write_bytes(data)
        answer = await self.release(self.runtime, declaration)
        self.assertEqual(RELEASED, answer["status"])

    async def test_a_record_that_cannot_be_read_at_the_comparison(self):
        """Refused with the code of the store, not a bare server error."""

        declaration = await self.ready()
        before = self.facts(declaration), self.rows()
        for store, error, code in (
            (self.service.repository, ChangePlanStorageError,
             ErrorCode.CHANGE_PLAN_STORAGE_ERROR),
            (self.service.task_repository, ExecutionTaskStorageError,
             ErrorCode.EXECUTION_TASK_STORAGE_ERROR),
        ):
            for how in ({"side_effect": error("synthetic")}, {"return_value": None}):
                with self.subTest(code=code.value, how=list(how)), patch.object(
                    store, "read_for_inspection", **how
                ):
                    with self.assertRaises(audit.GovernanceError) as caught:
                        await self.release(self.runtime, declaration)
                    self.assertEqual(code, caught.exception.code)
                    self.assert_nothing_happened(declaration, before)

    async def test_a_record_that_is_not_there_exactly_once(self):
        declaration = await self.ready()
        before = self.facts(declaration), self.rows()
        for name, (path, put) in self.other_names(declaration).items():
            with self.subTest(name):
                put(path)
                try:
                    with self.assertRaises(audit.GovernanceError) as caught:
                        await self.release(self.runtime, declaration)
                    self.assertEqual(
                        self.STORE_ALREADY_REFUSES.get(
                            name, ErrorCode.EXECUTION_TASK_INVALID_STATE),
                        caught.exception.code)
                    self.assert_nothing_happened(declaration, before)
                finally:
                    path.unlink()
        answer = await self.release(self.runtime, declaration)
        self.assertEqual(RELEASED, answer["status"])
        self.assertEqual(1, len(self.asked))
        self.assert_finished(declaration, audit.ADMIN)

    async def test_a_folder_that_cannot_be_listed(self):
        """Only the look at the names fails: refused, no bare server error."""

        declaration = await self.ready()
        before = self.facts(declaration), self.rows()
        plans, tasks = self.service.repository, self.service.task_repository
        alone = self.runtime._stored_records_are_alone
        for folder in (
            plans.root, plans.operational_root, tasks.root, tasks.quarantine
        ):
            for how, number in (
                (OPENING, errno.EIO), (MIDDLE, errno.EACCES), (GONE, errno.ENOENT)
            ):
                listing = FailedListing(folder, how, number=number)

                def failing(*arguments):
                    with patch("os.scandir", listing):
                        return alone(*arguments)

                with self.subTest(folder=folder.name, how=how), patch.object(
                    self.runtime, "_stored_records_are_alone", failing
                ):
                    with self.assertRaises(audit.GovernanceError) as caught:
                        await self.release(self.runtime, declaration)
                    self.assertEqual(
                        ErrorCode.EXECUTION_TASK_INVALID_STATE,
                        caught.exception.code)
                    self.assertTrue(listing.failed)
                    self.assert_nothing_happened(declaration, before)
        answer = await self.release(self.runtime, declaration)
        self.assertEqual(RELEASED, answer["status"])

    async def test_a_copy_of_the_plan_in_quarantine_does_not_matter(self):
        declaration = await self.ready()
        data = self.record_files(declaration)["plan"].read_bytes()
        plans = self.service.repository
        for folder in (plans.quarantine, plans.operational_quarantine):
            (folder / f"{declaration['plan_id']}.7.corrupt").write_bytes(data)
        answer = await self.release(self.runtime, declaration)
        self.assertEqual(RELEASED, answer["status"])
        self.assert_finished(declaration, audit.ADMIN)

    async def test_keeping_the_hold_compares_nothing(self):
        declaration = await self.ready()
        path, text = self.changes(declaration)["the task of a changed plan"]
        path.write_text(text)
        state = self.facts(declaration)
        answer = await self.runtime.reconcile_child(
            child_id=declaration["child_id"], action="retain_hold",
            record_generation=state["record_generation"],
            prepared_hash=declaration["prepared_operation_hash"],
            hold_generation_binding=",".join(
                f"{item['key']}:{item['generation']}"
                for item in state["selective_hold_tokens"]),
            authorized_principal=pages.release.PRINCIPAL)
        self.assertEqual("hold_retained", answer["status"])
        self.assertTrue(self.rows())


class DecidedReleasePageTests(_Changed):
    def panel(self):
        app = create_approval_application(
            pages._Shim(self.service), administrator_verifier=admin_verifier())
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 12345)),
            base_url="http://panel.invalid", headers=pages.HEADERS)
        self.addAsyncCleanup(client.aclose)
        return client

    async def pressed(self, how=None):
        declaration = await self.ready()
        client, child_id = self.panel(), declaration["child_id"]
        form = pages.forms((await client.get(f"/f3/{child_id}")).text)[ACTION]
        if how is None:
            answer = await client.post(f"/f3/{child_id}/reconcile", data=form)
        else:
            with stored.writes_fail(self.runtime.locks, how):
                answer = await client.post(f"/f3/{child_id}/reconcile", data=form)
        self.assertEqual(200, answer.status_code)
        return declaration, client, answer.text

    async def test_the_page_says_what_is_known(self):
        for how in stored.FAILURES:
            with self.subTest(how=how):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration, client, text = await self.pressed(how)
                self.assertIn("<h1>Lock release not finished</h1>", text)
                self.assertIn("The release is decided and stored.", text)
                self.assertIn("The server tries again by itself.", text)
                self.assertNotIn("Reconciliation recorded", text)
                self.assertNotIn(RELEASED, text)
                self.assertNotIn("synthetic", text)
                # Listed until it is done, and so is its own page.
                child_id = declaration["child_id"]
                own = f"{pages.HEADERS['X-Ingress-Path']}/f3/{child_id}"
                self.assertIn(f'href="{own}"', text)
                self.assertNotIn("the list again", text)
                self.assertIn(child_id, (await client.get("/f3")).text)
                self.assertEqual(
                    200, (await client.get(f"/f3/{child_id}")).status_code)
                await self.finished(declaration)
                self.assertNotIn(child_id, (await client.get("/f3")).text)
                self.assertEqual(
                    404, (await client.get(f"/f3/{child_id}")).status_code)

    async def test_a_record_changed_between_the_page_and_the_click(self):
        for name in ("the task of a changed plan", "a changed plan"):
            with self.subTest(name):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.ready()
                client, child_id = self.panel(), declaration["child_id"]
                form = pages.forms(
                    (await client.get(f"/f3/{child_id}")).text)[ACTION]
                before = self.facts(declaration), self.rows()
                path, text = self.changes(declaration)[name]
                data = path.read_bytes()
                path.write_text(text)
                answer = await client.post(f"/f3/{child_id}/reconcile", data=form)
                self.assertEqual(409, answer.status_code)
                self.assertNotIn(RELEASED, answer.text)
                self.assert_nothing_happened(declaration, before)
                path.write_bytes(data)
                form = pages.forms(
                    (await client.get(f"/f3/{child_id}")).text)[ACTION]
                answer = await client.post(f"/f3/{child_id}/reconcile", data=form)
                self.assertEqual(200, answer.status_code)
                self.assertIn(RELEASED, answer.text)
                self.assert_finished(declaration, audit.ADMIN)

    async def test_a_name_that_appears_between_the_page_and_the_click(self):
        declaration = await self.ready()
        client, child_id = self.panel(), declaration["child_id"]
        before = self.facts(declaration), self.rows()
        for name, (path, put) in self.other_names(declaration).items():
            with self.subTest(name):
                form = pages.forms(
                    (await client.get(f"/f3/{child_id}")).text)[ACTION]
                put(path)
                try:
                    answer = await client.post(
                        f"/f3/{child_id}/reconcile", data=form)
                finally:
                    path.unlink()
                self.assertEqual(409, answer.status_code)
                self.assertNotIn(RELEASED, answer.text)
                self.assert_nothing_happened(declaration, before)
        form = pages.forms((await client.get(f"/f3/{child_id}")).text)[ACTION]
        answer = await client.post(f"/f3/{child_id}/reconcile", data=form)
        self.assertEqual(200, answer.status_code)
        self.assertIn(RELEASED, answer.text)
        self.assert_finished(declaration, audit.ADMIN)

    async def test_the_page_after_a_lock_file_was_damaged(self):
        """The answer is written although the list cannot be read."""

        for name, damaged in DAMAGED.items():
            with self.subTest(damage=name):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.ready()
                client, child_id = self.panel(), declaration["child_id"]
                form = pages.forms(
                    (await client.get(f"/f3/{child_id}")).text)[ACTION]
                good = self.lock_file().read_bytes()
                with DecidedReleaseTests.damaged_after_the_decision(self, damaged):
                    answer = await client.post(
                        f"/f3/{child_id}/reconcile", data=form)
                self.assertEqual(200, answer.status_code)
                self.assertIn("<h1>Lock release not finished</h1>", answer.text)
                self.assertNotIn("invalid or stale", answer.text)
                self.lock_file().write_bytes(good)
                await self.finished(declaration)

    async def test_its_own_page_is_there_when_the_list_ends_before_it(self):
        declaration, client, _text = await self.pressed(stored.FAILURES[0])
        child_id = declaration["child_id"]
        with patch.object(runtime_module, "RECONCILIATION_LIST_LIMIT", 0):
            listed = await client.get("/f3")
            self.assertEqual(200, listed.status_code)
            self.assertNotIn(child_id, listed.text)
            shown = await client.get(f"/f3/{child_id}")
        self.assertEqual(200, shown.status_code)
        self.assertIn(child_id, shown.text)

    async def test_a_confirmed_release_is_shown_as_before(self):
        declaration, _client, text = await self.pressed()
        self.assertIn("<h1>Reconciliation recorded</h1>", text)
        self.assertIn(RELEASED, text)
        self.assertNotIn("not finished", text)
        self.assert_finished(declaration, audit.ADMIN)


if __name__ == "__main__":
    unittest.main()
