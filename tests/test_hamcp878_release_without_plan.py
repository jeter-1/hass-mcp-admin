"""HAMCP-878: a hold whose plan or parent task is gone can be released.

An administrator may release it only with proof that is stored: the change was
verified before, or it was sent 24 hours ago and can never be an undo. The
decision is written first, then the stored tokens go, then the lock rows. The
answer says what is stored afterwards. Nothing asks or changes Home Assistant.

A "restart" here builds the runtime again over the same store and runs its
first recovery with the trigger "startup"; it uses the same parts as the start.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import errno
import hashlib
import itertools
import json
import os
from pathlib import Path
import stat
import unittest
from unittest.mock import patch

from tests import test_hamcp777_set_aside_steps as set_aside
from tests import test_hamcp797_missing_plan_passes as passes
from tests import test_hamcp797_missing_plan_undo as undo
from tests import test_hamcp797_timed_hold_each_operation as timed
from tests import test_hamcp797_unpromoted_hold as unpromoted
from tests.test_hamcp937_passing_read_error import out_of_reach, unreadable

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.locks import (
    HoldReleaseResult,
    LockStorageError,
    SetAsideLocks,
    SetAsideStep,
)
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.f3_runtime.repository import ExecutionStorageError
from ha_mcp_engineering.governance.storage import SetAsideRecords

PRINCIPAL = "home_assistant_admin_ingress:fixture"
DECIDED = "f3_hold_release_decided"
OLD_ACTIONS = (
    "retain_hold", "release_hold_after_verified_resolution",
    "close_manual_review_unresolved", "rerun_verification",
)
BOUND = ("record_generation", "prepared_hash", "proof", "rows_hash")


class _Stop(BaseException):
    """The process ends here."""


def _digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).hexdigest()


def _earlier(value):
    return (datetime.fromisoformat(value) - timedelta(seconds=7)).isoformat()


def without_inherited_tests(case):
    for name in dir(case):
        if name.startswith("test_") and name not in vars(case):
            setattr(case, name, None)
    return case


class _Release:
    """The page's two calls, and what is stored before and after them."""

    @property
    def f3(self):
        return getattr(self, "own_runtime", None) or self.runtime

    def offer(self, child_id):
        return self.f3.hold_release_offer(child_id)

    def assert_not_offered(self, child_id, reason):
        """Not offered, and a press that comes anyway changes nothing."""

        self.assertEqual(
            {"offered": False, "reason": reason}, self.offer(child_id))
        before = self.store_bytes()
        result = self.f3.release_hold_without_plan(
            child_id=child_id, record_generation=1, prepared_hash="0" * 64,
            proof="verified", rows_hash="0" * 64, authorized_principal=PRINCIPAL)
        self.assertEqual(("refused", reason), (result["status"], result["reason"]))
        self.assertEqual(before, self.store_bytes())
        self.assertEqual([], self.decisions())

    def press(self, child_id, offer, **changed):
        """One press of the button, bound to what the page showed."""

        self.assertTrue(offer["offered"], offer)
        result = self.f3.release_hold_without_plan(
            child_id=child_id, authorized_principal=PRINCIPAL,
            **{**{name: offer[name] for name in BOUND}, **changed})
        self.assertEqual(child_id, result["child_id"])
        return result["status"], result["reason"]

    def own_rows(self, child_id):
        return [
            item.to_dict() for item in self.f3.locks.records()
            if item.task_id == child_id
        ]

    def hold_tokens(self, child_id):
        return self.f3.children.runtime(child_id)["selective_hold_tokens"]

    def store_bytes(self):
        """The lock file and every step record, byte for byte."""

        paths = [Path(self.f3.locks.state_path),
                 *Path(self.f3.children.root).rglob("*.json")]
        return {str(path): path.read_bytes() for path in paths if path.is_file()}

    def audit_log(self):
        path = Path(self.f3.service.audit.path)
        return ([json.loads(line) for line in path.read_text().splitlines()]
                if path.exists() else [])

    def decisions(self):
        return [item for item in self.audit_log() if item.get("event") == DECIDED]

    def assert_released(self, child_id, *, decisions=1):
        self.assertEqual([], self.own_rows(child_id))
        self.assertEqual([], self.hold_tokens(child_id))
        self.assertEqual(decisions, len(self.decisions()))
        self.assertTrue(self.f3.readiness_state()["execution_ready"])
        self.assertEqual({}, dict(self.f3._readiness_faults))

    async def assert_old_actions_do_not_release(self, child_id):
        """Why the new one is needed: no other action ends this hold."""

        rows = self.own_rows(child_id)
        declaration = self.f3.children.declaration(child_id)
        for action in OLD_ACTIONS:
            state = self.f3.children.runtime(child_id)
            with self.subTest(old_action=action), self.assertRaises(GovernanceError):
                await self.f3.reconcile_child(
                    child_id=child_id, action=action,
                    record_generation=state["record_generation"],
                    prepared_hash=declaration["prepared_operation_hash"],
                    hold_generation_binding=",".join(
                        f"{item['key']}:{item['generation']}"
                        for item in state["selective_hold_tokens"]),
                    authorized_principal=PRINCIPAL)
        self.assertEqual(rows, self.own_rows(child_id))


class _Script(passes._MissingPlan, _Release):
    """A script change; its operation can be an undo, so its hold lasts."""

    async def restart(self):
        self._compose()
        await self.recover("startup")

    async def held(self):
        """Verified, its lock never released, its plan gone: held for good."""

        child_id, plan = await self.finished_script()
        plan.unlink()
        await self.restart()
        await self.recover()
        self.assert_held(child_id)
        return child_id

    async def held_by_two_keys(self, more=("home_assistant:core",)):
        """A verified helper change whose hold has two lock rows, or one.

        No operation of today that can be offered declares more than one key.
        Here the step declares ``more`` of its own lock keys as well.
        """

        declare = runtime_module.child_declaration

        def two_keys(*, selective_hold_keys, **options):
            return declare(
                selective_hold_keys=(*selective_hold_keys, *more), **options)

        with patch.object(runtime_module, "child_declaration", two_keys):
            child_id, plan = await self.finished_with_lock(await self._helper_plan())
        self.plan_file = plan, plan.read_bytes()
        plan.unlink()
        with patch.object(runtime_module, "_NEVER_AN_UNDO_CAPABILITIES", frozenset()):
            await self.recover()
        self.assert_held(child_id)
        self.assertEqual(1 + len(more), len(self.own_rows(child_id)))
        return child_id


without_inherited_tests(_Script)


class ReleaseTests(_Script):
    async def test_a_verified_change_without_its_plan(self):
        child_id = await self.held()
        await self.assert_old_actions_do_not_release(child_id)
        rows, before = self.own_rows(child_id), self.traffic()
        offer = self.offer(child_id)
        self.assertEqual("verified", offer["proof"])
        self.assertEqual(["plan"], offer["missing_records"])
        self.clock[0] += timedelta(seconds=40)
        pressed_at = self.clock[0]
        self.assertEqual(("released", None), self.press(child_id, offer))
        self.assertEqual(before, self.traffic())
        self.assert_released(child_id)
        self.assertEqual(
            "hold_release_finalized",
            self.f3.children.runtime(child_id)["reconciliation_result"])
        (entry,) = self.decisions()
        self.assertEqual(rows, entry["hold_rows"])
        self.assertEqual(
            ("decided", "verified", "succeeded_verified", ["plan"], child_id),
            tuple(entry[name] for name in (
                "result_status", "proof", "outcome", "missing_records",
                "child_execution_id")))
        self.assertNotIn(PRINCIPAL, json.dumps(entry))
        # Worked out here, from what was stored and who pressed when.
        self.assertEqual(
            (_digest({"principal": PRINCIPAL}), _digest({"rows": rows}),
             pressed_at.isoformat()),
            (entry["authority_hash"], entry["rows_hash"], entry["decided_at"]))
        with self.subTest("a later start owes nothing"):
            await self.restart()
            await self.recover()
            self.assert_released(child_id)
            self.assertEqual([], self.f3.reconciliation_page()["items"])

    async def test_a_verified_change_without_its_plan_and_its_task(self):
        child_id, plan = await self.finished_script()
        task_id = self.f3.children.declaration(child_id)["public_task_id"]
        plan.unlink()
        self.task_path(task_id).unlink()
        await self.restart()
        await self.recover()
        self.assert_held(child_id)
        # No task leads to it any more: the page finds it by its lock rows.
        self.assertEqual([], self.f3._reconciliation_items())
        page = self.f3.reconciliation_page()
        self.assertEqual([child_id], [item["child_id"] for item in page["items"]])
        self.assertEqual(
            child_id, self.f3.reconciliation_item(child_id)["child_id"])
        offer = self.offer(child_id)
        self.assertEqual(["plan", "task"], offer["missing_records"])
        self.assertEqual(("released", None), self.press(child_id, offer))
        self.assert_released(child_id)
        self.assertEqual([], self.f3.reconciliation_page()["items"])
        self.assertIsNone(self.f3.reconciliation_item(child_id))

    async def test_the_target_can_be_changed_again(self):
        child_id = await self.held()
        plan = await self._script_plan()
        await self.approve(plan)
        with self.subTest("refused while the hold is there"):
            result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
            self.assertEqual("failed_pre_dispatch", result["task_state"])
        self.press(child_id, self.offer(child_id))
        plan = await self._script_plan()
        await self.approve(plan)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])

    async def test_a_hold_with_two_lock_rows_goes_whole(self):
        child_id = await self.held_by_two_keys()
        offer = self.offer(child_id)
        self.assertEqual("verified", offer["proof"])
        self.assertEqual(("released", None), self.press(child_id, offer))
        self.assert_released(child_id)

    async def test_a_hold_with_two_lock_rows_stays_whole(self):
        for at in (0, -1):
            with self.subTest(row=at):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.held_by_two_keys()
                offer = self.offer(child_id)
                key = self.own_rows(child_id)[at]["key"]

                def other(item, key=key):
                    if item.key == key:
                        item.acquired_at = _earlier(item.acquired_at)

                self.edit_rows(child_id, other)
                rows = self.own_rows(child_id)
                self.assertEqual(
                    ("refused", "changed_since_the_page"),
                    self.press(child_id, offer))
                self.assertEqual(rows, self.own_rows(child_id))

                def cut(state, key=key):
                    state["records"].remove(next(
                        item for item in state["records"]
                        if item.task_id == child_id and item.key == key))
                    return None, True

                self.f3.locks._transact(cut)
                self.assert_not_offered(child_id, "rows_differ")
                self.assertEqual(len(rows) - 1, len(self.own_rows(child_id)))

    async def test_24_hours_for_a_change_that_is_never_an_undo(self):
        task_id = await self._dispatch_helper_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        with patch.object(runtime_module, "_NEVER_AN_UNDO_CAPABILITIES", frozenset()):
            self.plan_path(parent.plan_id).unlink()
            await self.recover()
        self.assert_held(child_id)
        sent = self.f3._committed_at(self.f3.children.get(child_id))
        self.clock[0] = sent + timedelta(hours=24) - timedelta(seconds=1)
        self.assert_not_offered(child_id, "not_proven")
        self.clock[0] = sent + timedelta(hours=24)
        offer = self.offer(child_id)
        self.assertEqual("unconfirmed_24h", offer["proof"])
        before = self.traffic()
        self.assertEqual(("released", None), self.press(child_id, offer))
        self.assertEqual(before, self.traffic())
        self.assert_released(child_id)
        # The release settles the lock, never the result.
        self.assertEqual(
            "manual_review_required",
            self.f3.children.get(child_id).normalized_outcome)


class RefusalTests(_Script):
    async def test_a_script_change_in_doubt_stays_held(self):
        child_id, plan, _plan_id = await self.sent_script()
        plan.unlink()
        await self.recover()
        self.clock[0] += timedelta(days=3)
        await self.recover()
        self.assert_held(child_id)
        self.assert_not_offered(child_id, "not_proven")

    async def test_the_plan_and_the_task_are_there(self):
        child_id, _plan = await self.finished_script()
        self.assert_not_offered(child_id, "records_exist")

    async def test_a_damaged_plan_is_not_a_missing_one(self):
        child_id, plan = await self.finished_script()
        plan.write_text("{")
        self.assert_not_offered(child_id, "records_unreadable")

    async def test_a_damaged_task_is_not_a_missing_one(self):
        child_id = await self.held()
        task_id = self.f3.children.declaration(child_id)["public_task_id"]
        self.task_path(task_id).write_text("{")
        self.assert_not_offered(child_id, "records_unreadable")

    async def test_a_file_that_cannot_be_looked_at_is_not_missing(self):
        """The other record is gone, so only this file keeps the hold."""

        child_id = await self.held_by_two_keys()
        plan, data = self.plan_file
        task = self.task_path(self.f3.children.declaration(child_id)["public_task_id"])
        kept = task.read_bytes()
        repositories = (self.f3.service.repository, self.f3.service.task_repository)
        for name in ("task", "plan"):
            path = task if name == "task" else plan
            if name == "plan":
                plan.write_bytes(data)
                task.unlink()
            for number in (errno.EIO, errno.EACCES):
                for rebuilt in (False, True):
                    with self.subTest(
                        file=name, error=errno.errorcode[number], rebuilt=rebuilt
                    ), out_of_reach(path, OSError(number, "made up")):
                        if rebuilt:
                            for repository in repositories:
                                repository.rebuild_navigation_index()
                        self.assert_not_offered(child_id, "records_unreadable")
        with self.subTest("the plan is really gone"):
            plan.unlink()
            task.write_bytes(kept)
            self.assertTrue(self.offer(child_id)["offered"])

    async def test_ordinary_lock_rows_are_not_a_hold(self):
        child_id, plan = await self.finished_script()
        plan.unlink()
        self.assert_not_offered(child_id, "not_a_hold")

    async def test_a_step_that_has_not_ended(self):
        task_id = await self._dispatch_script_observing(failed_reads=50)
        (declaration,) = self.f3.children.declarations_for_task(task_id)
        self.plan_path(declaration["plan_id"]).unlink()
        self.assert_not_offered(declaration["child_id"], "not_finished")

    async def test_the_stored_tokens_do_not_match_the_rows(self):
        child_id = await self.held()
        state = self.f3.children.runtime(child_id)
        self.f3.children.update_runtime(
            child_id, changes={"selective_hold_tokens": []}, expected=state)
        self.assert_not_offered(child_id, "rows_differ")

    async def test_a_release_that_was_decided_before(self):
        child_id = await self.held()
        real = self.f3.children.runtime
        with patch.object(
            self.f3.children, "runtime",
            lambda name: {**real(name), "hold_release_authority": {"reason": "x"}},
        ):
            self.assert_not_offered(child_id, "release_already_decided")

    async def test_another_step_of_the_change(self):
        child_id = await self.held()
        real = self.f3.children.declarations_for_task
        other = "f" * 64
        declared = real(self.f3.children.declaration(child_id)["public_task_id"])
        two = (*declared, {**declared[0], "child_id": other})
        get = self.f3.children.get

        def second(terminal):
            step = type("Step", (), {"terminal": terminal})
            return lambda name: step if name == other else get(name)

        with self.subTest("the list of the steps is gone"), patch.object(
            self.f3.children, "declarations_for_task", return_value=()
        ):
            self.assert_not_offered(child_id, "another_step_open")
        with patch.object(
            self.f3.children, "declarations_for_task", return_value=two
        ):
            with self.subTest("it has not ended"), patch.object(
                self.f3.children, "get", second(False)
            ):
                self.assert_not_offered(child_id, "another_step_open")
            with self.subTest("it still has a lock row"), patch.object(
                self.f3.children, "get", second(True)
            ):
                rows = self.f3.locks.records()
                more = type(rows[0]).from_dict({
                    **rows[0].to_dict(), "task_id": other, "key": "script:other"})
                with patch.object(
                    self.f3.locks, "records", return_value=(*rows, more)
                ):
                    self.assert_not_offered(child_id, "another_step_open")
            with self.subTest("it ended and has no lock"), patch.object(
                self.f3.children, "get", second(True)
            ):
                self.assertTrue(self.offer(child_id)["offered"])

    async def test_no_lock(self):
        child_id = await self.held()
        self.press(child_id, self.offer(child_id))
        self.assertEqual("no_hold", self.offer(child_id)["reason"])

    async def test_pressed_twice(self):
        child_id = await self.held()
        offer = self.offer(child_id)
        self.assertEqual(("released", None), self.press(child_id, offer))
        after = self.store_bytes()
        self.assertEqual(("refused", "no_hold"), self.press(child_id, offer))
        self.assertEqual(after, self.store_bytes())
        self.assertEqual(1, len(self.decisions()))

    async def test_every_part_the_page_bound_must_still_be_so(self):
        child_id = await self.held()
        offer, before = self.offer(child_id), self.store_bytes()
        for name, value in (
            ("record_generation", offer["record_generation"] + 1),
            ("prepared_hash", "0" * 64),
            ("proof", "unconfirmed_24h"),
            ("rows_hash", "0" * 64),
        ):
            with self.subTest(part=name):
                self.assertEqual(
                    ("refused", "changed_since_the_page"),
                    self.press(child_id, offer, **{name: value}))
                self.assertEqual(before, self.store_bytes())
        self.assertEqual([], self.decisions())

    async def test_only_an_administrator_of_the_page(self):
        child_id = await self.held()
        offer, before = self.offer(child_id), self.store_bytes()
        for principal in (None, "", "someone", "home_assistant_admin_ingress:" + "x" * 180):
            with self.subTest(principal=principal), self.assertRaises(GovernanceError):
                self.f3.release_hold_without_plan(
                    child_id=child_id, authorized_principal=principal,
                    **{name: offer[name] for name in BOUND})
        self.assertEqual(before, self.store_bytes())
        self.assertEqual([], self.decisions())

    async def test_a_row_that_changed_after_the_page(self):
        """Refused with nothing changed, and offered again."""

        child_id = await self.held()
        for name, change in (
            ("lease_expires_at", _earlier),
            ("acquired_at", _earlier),
            ("evidence_references", lambda value: (*value, "synthetic")),
        ):
            with self.subTest(field=name):
                offer = self.offer(child_id)
                self.edit_rows(
                    child_id,
                    lambda item: setattr(item, name, change(getattr(item, name))))
                before = self.store_bytes()
                self.assertEqual(
                    ("refused", "changed_since_the_page"),
                    self.press(child_id, offer))
                self.assertEqual(before, self.store_bytes())
                self.assertEqual([], self.decisions())
                self.assert_held(child_id)
                self.assertTrue(self.offer(child_id)["offered"])
        self.assertEqual(
            ("released", None), self.press(child_id, self.offer(child_id)))

    async def test_a_row_that_is_not_the_steps_own_any_more(self):
        for name, change in (
            ("generation", lambda value: value + 1),
            ("mode", lambda value: "shared" if value == "exclusive" else "exclusive"),
            ("owner_id", lambda value: "x" * len(value)),
        ):
            with self.subTest(field=name):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.held()
                self.edit_rows(
                    child_id,
                    lambda item: setattr(item, name, change(getattr(item, name))))
                self.assert_not_offered(child_id, "rows_differ")

    async def test_without_the_audit_entry_nothing_changes(self):
        child_id = await self.held()
        audit, offer = self.f3.service.audit, self.offer(child_id)
        before = self.store_bytes()

        def refused():
            self.assertEqual(
                ("refused", "audit_not_written"), self.press(child_id, offer))
            self.assertEqual(before, self.store_bytes())
            self.assertEqual([], self.decisions())

        with self.subTest("the log is off"), patch.object(audit, "enabled", False):
            refused()
        with self.subTest("the log refuses"), patch.object(
            audit, "write_batch", return_value=0
        ):
            refused()
        with self.subTest("the entry would be cut"), patch.object(
            audit, "max_payload_chars", 600
        ):
            refused()
        with self.subTest("a value would be masked"), patch.object(
            audit, "sanitize", lambda entry: {**entry, "plan_id": "[REDACTED]"}
        ):
            refused()
        self.f3.service.audit = None
        try:
            with self.subTest("there is no log"):
                self.assertEqual(
                    ("refused", "audit_not_written"), self.press(child_id, offer))
                self.assertEqual(before, self.store_bytes())
        finally:
            self.f3.service.audit = audit
        self.assertEqual(("released", None), self.press(child_id, offer))
        self.assertEqual(1, len(self.decisions()))


class SingleGuardTests(_Script):
    """Each check alone: nothing else in these states would refuse."""

    def step(self, child_id, change):
        """The execution record of one step, as ``change`` leaves it."""

        kept = self.f3.children.get

        def get(name):
            record = kept(name)
            return change(record) if name == child_id else record

        return patch.object(self.f3.children, "get", get)

    async def test_each_sign_of_a_set_aside_change_is_enough(self):
        child_id = await self.held()
        declared = self.f3.children.declaration(child_id)
        plan_id, task_id = declared["plan_id"], declared["public_task_id"]
        stores = (self.service.repository, self.service.task_repository)
        for store, (name, value) in itertools.product(stores, (
            ("plan_ids", plan_id), ("task_ids", task_id), ("step_ids", child_id),
        )):
            with self.subTest(store=type(store).__name__, sign=name), patch.object(
                store, "_set_aside", SetAsideRecords(**{name: frozenset({value})})
            ):
                self.assertTrue(self.f3._is_set_aside(child_id, plan_id, task_id))
                self.assertEqual("set_aside", self.offer(child_id)["reason"])
        with self.subTest(sign="its locks"), patch.object(
            self.f3.locks, "set_aside_locks", return_value=SetAsideLocks(
                steps={child_id: SetAsideStep(plan_id, False)})
        ):
            self.assert_not_offered(child_id, "set_aside")
            note = self.f3.reconciliation_item(child_id)["hold_note"]
            self.assertIn("set aside", note)
            self.assertNotIn("ends by itself", note)
        self.assertTrue(self.offer(child_id)["offered"])

    async def test_a_step_that_is_not_known_to_have_ended(self):
        child_id = await self.held()
        now = self.service.now()

        def later(name):
            def change(record):
                value = (now + timedelta(seconds=1)).isoformat()
                if name == "claim_expires_at":
                    record.claim_expires_at = value
                else:
                    record.dispatch_intent = {**record.dispatch_intent, name: value}
                return record
            return change

        def not_sent(record):
            record.dispatch_intent = None
            return record

        for name, change in (
            ("no execution record", lambda record: None),
            ("no sign that it was sent", not_sent),
            ("its reading time", later("evidence_deadline")),
            ("its claim", later("claim_expires_at")),
        ):
            with self.subTest(name), self.step(child_id, change):
                self.assert_not_offered(child_id, "not_finished")

    async def test_another_task_names_the_plan(self):
        """Its own task is not there, but the plan has one: not proven gone."""

        child_id = await self.held()
        self.task_path(
            self.f3.children.declaration(child_id)["public_task_id"]).unlink()
        await self.restart()
        self.assertEqual(
            ["plan", "task"], self.offer(child_id)["missing_records"])
        with patch.object(
            self.service.task_repository, "plan_task_for_inspection",
            return_value=object(),
        ):
            # The folder does not hold this task's file.
            self.assert_not_offered(child_id, "records_unreadable")
            with patch.object(
                self.f3, "_stored_records_are_alone", return_value=True
            ):
                self.assert_not_offered(child_id, "parent_active")

    async def test_one_row_of_two_is_no_hold(self):
        child_id = await self.held_by_two_keys()
        key = self.own_rows(child_id)[0]["key"]
        self.edit_rows(child_id, lambda item: setattr(
            item, "conflict_hold", item.key != key))
        self.assert_not_offered(child_id, "not_a_hold")

    async def test_an_undo_whose_plan_is_there_and_whose_task_is_gone(self):
        child_id = await self.held_by_two_keys()
        path, data = self.plan_file
        path.write_bytes(data)
        declared = self.f3.children.declaration(child_id)
        self.task_path(declared["public_task_id"]).unlink()
        with patch.object(self.f3.children, "declaration", return_value={
            **declared, "capability_id": "update_script_configuration",
        }):
            offer = self.offer(child_id)
            self.assertEqual((True, ["task"]), (
                offer["offered"], offer["missing_records"]))
            with patch.object(self.f3, "_undoes_a_change", return_value=True):
                self.assert_not_offered(child_id, "undo_not_ruled_out")
            with patch.object(
                self.f3, "_undoes_a_change",
                side_effect=GovernanceError(
                    runtime_module.ErrorCode.EXECUTION_TASK_STORAGE_ERROR),
            ):
                self.assert_not_offered(child_id, "records_unreadable")

    async def test_the_lock_file_cannot_be_read(self):
        child_id = await self.held()
        with patch.object(
            self.f3.locks, "records", side_effect=LockStorageError("synthetic")
        ):
            self.assertEqual("records_unreadable", self.offer(child_id)["reason"])

    async def test_a_step_record_written_after_the_check(self):
        """The newer record stays as it is, and so do the lock rows."""

        child_id = await self.held()
        audit, children = self.f3.service.audit, self.f3.children
        offer, rows, write = self.offer(child_id), self.own_rows(child_id), \
            audit.write_batch
        newer = {}

        def wrote(entries, **options):
            count = write(entries, **options)
            children.update_runtime(child_id, changes={
                "last_reconciliation_at": "2026-01-01T00:00:00+00:00"})
            newer.update(self.store_bytes())
            return count

        with patch.object(audit, "write_batch", wrote):
            self.assertEqual(
                ("refused", "changed_since_the_page"), self.press(child_id, offer))
        self.assertTrue(newer)
        self.assertEqual(newer, self.store_bytes())
        self.assertEqual(rows, self.own_rows(child_id))
        self.assertTrue(self.hold_tokens(child_id))

    async def test_when_the_fault_of_the_step_is_cleared(self):
        locks_error = LockStorageError("synthetic")
        for case, stays in (
            ("released", False), ("a row is left", True),
            ("the rows cannot be read", True), ("a newer fault", True),
            ("another step's fault", True),
        ):
            with self.subTest(case):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.held()
                locks, offer = self.f3.locks, self.offer(child_id)
                release, read = locks.release_exact_conflict_hold, locks.records
                fault = "recovery_child:" + (
                    "e" * 64 if case == "another step's fault" else child_id)
                self.f3._readiness_fault(fault)
                done = []

                def released(**options):
                    done.append(True)
                    if case == "a row is left":
                        return HoldReleaseResult.RELEASED
                    if case == "a newer fault":
                        self.f3._readiness_fault(fault)
                    return release(**options)

                def records():
                    if done and case == "the rows cannot be read":
                        raise locks_error
                    return read()

                with patch.object(
                    locks, "release_exact_conflict_hold", released
                ), patch.object(locks, "records", records):
                    self.assertEqual(
                        ("released", None), self.press(child_id, offer))
                self.assertTrue(done)
                self.assertEqual(
                    [fault] if stays else [], list(self.f3._readiness_faults))


class CombinationTests(_Script):
    """The old and the new answer over every combination of these states."""

    OPERATIONS = {
        "update_script_configuration": False,
        "set_exact_input_boolean_state": True,
        "restart_installed_home_assistant_addon": True,
    }

    def expected(self, *, plan, task, outcome, operation, hours, core_key):
        """The rule in words, written without looking at the product."""

        if (plan and task != "gone") or task == "active":
            return False
        never_an_undo = self.OPERATIONS[operation]
        if outcome == "succeeded_verified":
            # Only the plan can say that a change on this key is no undo.
            return never_an_undo or not core_key or plan
        return (
            outcome == "manual_review_required" and never_an_undo and hours == 24
        )

    async def test_what_is_released_now_and_was_refused_before(self):
        offered = 0
        for core_key in (False, True):
            await self.asyncTearDown()
            await self.asyncSetUp()
            child_id = await self.held_by_two_keys(
                ("home_assistant:core",) if core_key else ())
            offered += await self.compare(child_id, core_key)
        # 44 of 216 states. Three of the six stored states have a record gone
        # and no active task. Verified, 2 ages: 2 operations * 2 key sets * 3,
        # and the script 3 without the shared key, 1 with it. In doubt, at 24
        # hours only: 2 operations * 2 key sets * 3.
        self.assertEqual(2 * (12 + 3 + 1) + 12, offered)
        self.assertEqual(offered, self.wanted)

    wanted = 0

    async def compare(self, child_id, core_key):
        f3, tasks = self.f3, self.service.task_repository
        declared, kept = f3.children.declaration(child_id), f3.children.get
        task_path = self.task_path(declared["public_task_id"])
        task_bytes = task_path.read_bytes()
        plan_path, plan_bytes = self.plan_file
        task_now, sent = tasks.get, f3._committed_at(kept(child_id))
        offered = 0
        for plan, task, outcome, operation, hours in itertools.product(
            (True, False), ("ended", "active", "gone"),
            ("succeeded_verified", "manual_review_required", "failed_verified"),
            self.OPERATIONS, (23, 24),
        ):
            state = {"plan": plan, "task": task, "outcome": outcome,
                     "operation": operation, "hours": hours, "core_key": core_key}
            for path, data, there in (
                (plan_path, plan_bytes, plan), (task_path, task_bytes, task != "gone"),
            ):
                path.write_bytes(data) if there else path.unlink(missing_ok=True)
            self.clock[0] = sent + timedelta(hours=hours)

            def step(name, outcome=outcome):
                record = kept(name)
                record.normalized_outcome = outcome
                return record

            def parent(name, active=task == "active"):
                record = task_now(name)
                if active:
                    record.state = "running"
                return record

            with self.subTest(**state), patch.object(
                f3.children, "declaration",
                return_value={**declared, "capability_id": operation},
            ), patch.object(f3.children, "get", step), patch.object(
                tasks, "get", parent
            ):
                before, want = self.store_bytes(), self.expected(**state)
                self.wanted += want
                offer = self.offer(child_id)
                offered += offer["offered"]
                self.assertEqual(want, offer["offered"], offer)
                if want:
                    self.assertEqual(
                        "verified" if outcome == "succeeded_verified"
                        else "unconfirmed_24h", offer["proof"])
                if not plan or task == "gone":
                    # Before HAMCP-878 there was no way at all.
                    with self.assertRaises(GovernanceError):
                        await self.old_release(child_id)
                self.assertEqual(before, self.store_bytes())
        return offered

    async def old_release(self, child_id):
        state = self.f3.children.runtime(child_id)
        await self.f3.reconcile_child(
            child_id=child_id, action="release_hold_after_verified_resolution",
            record_generation=state["record_generation"],
            prepared_hash=self.f3.children.declaration(
                child_id)["prepared_operation_hash"],
            hold_generation_binding=",".join(
                f"{item['key']}:{item['generation']}"
                for item in state["selective_hold_tokens"]),
            authorized_principal=PRINCIPAL)


class FailureTests(_Script):
    """The answer after a failure says what is stored, and a start heals it."""

    async def fails(self, first, then=None, *, power_cut=False, child_id=None):
        """Release with one fault; the answer and what a restart makes of it."""

        child_id = child_id or await self.held()
        locks, children = self.f3.locks, self.f3.children
        path = Path(locks.state_path)
        offer, sent = self.offer(child_id), self.traffic()
        old, hold = path.read_bytes(), self.own_rows(child_id)
        fault = {"armed": True, "happened": False}
        fsync, update, sink = os.fsync, children.update_runtime, locks.event_sink

        def happens():
            fault.update(armed=False, happened=True)

        def hook(stage):
            if fault["armed"] and stage == first:
                happens()
                raise LockStorageError("synthetic")
            if stage == "before_state_read" and fault["happened"]:
                if then == "the file is gone":
                    path.unlink(missing_ok=True)
                elif then == "the read fails":
                    raise LockStorageError("synthetic")
                elif then == "another row":
                    state = json.loads(path.read_text())
                    for row in state["records"]:
                        if row["task_id"] == child_id:
                            row["acquired_at"] = _earlier(hold[0]["acquired_at"])
                    path.write_text(json.dumps(
                        state, sort_keys=True, separators=(",", ":")))

        def sync(descriptor):
            if (
                fault["armed"] and first == "the folder is not synced"
                and stat.S_ISDIR(os.fstat(descriptor).st_mode)
                and os.path.samestat(os.fstat(descriptor), os.stat(locks.root))
            ):
                happens()
                raise OSError("synthetic")
            return fsync(descriptor)

        def updated(name, *, changes, **options):
            if fault["happened"] and changes.get("selective_hold_tokens"):
                if then == "the tokens are not written":
                    raise ExecutionStorageError("synthetic")
                if then == "the record changed":
                    update(name, changes={
                        "last_reconciliation_at": self.clock[0].isoformat()})
            return update(name, changes=changes, **options)

        def event(value):
            if (first == "the event fails"
                    and value.get("event_type") == "conflict_hold_released"):
                raise RuntimeError("synthetic")
            return sink(value)

        with patch.object(locks, "_fault_hook", hook), \
                patch.object(locks, "event_sink", event), \
                patch.object(os, "fsync", sync), \
                patch.object(children, "update_runtime", updated):
            status, reason = self.press(child_id, offer)
        self.assertIsNone(reason)
        self.assertEqual(sent, self.traffic())
        self.assertEqual(1, len(self.decisions()))
        if power_cut:
            path.write_bytes(old)
        return child_id, status, hold

    async def healed(self, child_id):
        """After a restart: tokens again exactly from the rows, then released."""

        rows = self.own_rows(child_id)
        await self.restart()
        for _ in range(3):
            await self.recover()
        self.assertEqual(rows, self.own_rows(child_id))
        self.assert_held(child_id)
        self.assertEqual(
            ("released", None), self.press(child_id, self.offer(child_id)))
        self.assert_released(child_id, decisions=2)

    async def stays_released(self, child_id):
        await self.restart()
        await self.recover()
        self.assert_released(child_id)

    async def test_the_lock_file_was_not_replaced(self):
        child_id, status, hold = await self.fails("before_state_replace")
        self.assertEqual("not_released", status)
        self.assertEqual(hold, self.own_rows(child_id))
        self.assert_held(child_id)
        self.assertTrue(self.offer(child_id)["offered"])
        await self.healed(child_id)

    async def test_and_the_tokens_could_not_be_put_back(self):
        for then in ("the tokens are not written", "the record changed"):
            with self.subTest(then=then):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id, status, hold = await self.fails(
                    "before_state_replace", then)
                self.assertEqual("not_released", status)
                self.assertEqual(hold, self.own_rows(child_id))
                self.assertEqual([], self.hold_tokens(child_id))
                self.assertEqual("rows_differ", self.offer(child_id)["reason"])
                await self.healed(child_id)

    async def test_the_rows_are_gone_and_it_is_not_sure_they_stay_so(self):
        for first in ("after_state_replace", "the folder is not synced"):
            with self.subTest(first=first):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id, status, _hold = await self.fails(first)
                self.assertEqual("gone_unconfirmed", status)
                self.assertEqual([], self.own_rows(child_id))
                self.assertEqual([], self.hold_tokens(child_id))
                self.assertNotEqual(
                    "hold_release_finalized",
                    self.f3.children.runtime(child_id)["reconciliation_result"])
                await self.stays_released(child_id)

    async def test_the_old_rows_are_back_after_a_power_cut(self):
        child_id, status, hold = await self.fails(
            "the folder is not synced", power_cut=True)
        self.assertEqual("gone_unconfirmed", status)
        self.assertEqual(hold, self.own_rows(child_id))
        await self.healed(child_id)

    async def test_the_result_cannot_be_read(self):
        for first, remain in (
            ("before_state_replace", True), ("after_state_replace", False),
        ):
            with self.subTest(first=first):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id, status, hold = await self.fails(first, "the read fails")
                self.assertEqual("result_not_known", status)
                self.assertEqual([], self.hold_tokens(child_id))
                self.assertEqual(hold if remain else [], self.own_rows(child_id))
                self.assertNotEqual(
                    "hold_release_finalized",
                    self.f3.children.runtime(child_id)["reconciliation_result"])
                await (self.healed if remain else self.stays_released)(child_id)

    async def test_a_missing_lock_file_is_not_a_release(self):
        """It reads as an empty one, so it must not end the step."""

        child_id, status, _hold = await self.fails(
            "before_state_replace", "the file is gone")
        self.assertEqual("result_not_known", status)
        self.assertFalse(Path(self.f3.locks.state_path).exists())
        self.assertEqual([], self.hold_tokens(child_id))
        self.assertNotEqual(
            "hold_release_finalized",
            self.f3.children.runtime(child_id)["reconciliation_result"])

    async def test_another_row_is_there_afterwards(self):
        child_id, status, hold = await self.fails(
            "before_state_replace", "another row")
        self.assertEqual("result_not_known", status)
        self.assertEqual([], self.hold_tokens(child_id))
        self.assertEqual(len(hold), len(self.own_rows(child_id)))

    async def test_a_failed_event_does_not_undo_the_release(self):
        child_id, status, _hold = await self.fails("the event fails")
        self.assertEqual("released", status)
        await self.stays_released(child_id)

    async def test_the_step_record_cannot_be_written(self):
        child_id = await self.held()
        offer, before = self.offer(child_id), self.store_bytes()
        with patch.object(
            self.f3.children, "update_runtime",
            side_effect=ExecutionStorageError("synthetic"),
        ):
            self.assertEqual(("not_released", None), self.press(child_id, offer))
        self.assertEqual(before, self.store_bytes())
        self.assert_held(child_id)

    async def test_the_step_record_changed_in_between(self):
        child_id = await self.held()
        offer, before = self.offer(child_id), self.store_bytes()
        with patch.object(
            self.f3.children, "update_runtime",
            side_effect=runtime_module.ExecutionClaimLost("synthetic"),
        ):
            self.assertEqual(
                ("refused", "changed_since_the_page"), self.press(child_id, offer))
        self.assertEqual(before, self.store_bytes())
        self.assert_held(child_id)


class OldResultTests(FailureTests):
    """A release that is not confirmed leaves the step's older result there.

    No later pass may read a duty out of it, whatever it was.
    """

    MARK = "hold_release_finalized"
    CLEANUP = runtime_module.TERMINAL_PARENT_CLEANUP_PENDING
    #: Every result such a hold can have. A retry also has a wait and a fault.
    RESULTS = (
        None, "transition_processed", "observation_pending",
        runtime_module.RECORD_AUDIT_PENDING_REASON,
        "read_only_reconciliation_completed", "hold_retained",
        "manual_review_closed_unresolved_hold_retained",
    )
    RETRIES = (
        "bounded_retry", runtime_module.TERMINAL_PARENT_READBACK_PENDING, CLEANUP,
    )

    async def in_doubt(self):
        """A helper change that never was confirmed, sent a day ago."""

        task_id = await self._dispatch_helper_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        with patch.object(runtime_module, "_NEVER_AN_UNDO_CAPABILITIES", frozenset()):
            self.plan_path(parent.plan_id).unlink()
            await self.recover()
        self.assert_held(child_id)
        self.clock[0] += timedelta(hours=24)
        return child_id

    def result(self, child_id):
        return self.f3.children.runtime(child_id)["reconciliation_result"]

    def older(self, child_id, value):
        retry = value in self.RETRIES
        self.f3.children.update_runtime(child_id, changes={
            "reconciliation_result": value,
            "backoff_seconds": 300 if retry else 0,
            "next_eligible_at": (
                self.clock[0] + timedelta(seconds=300)).isoformat()
            if retry else None,
        })
        if retry:
            self.f3._readiness_fault("recovery_child:" + child_id)

    async def seen(self, child_id):
        """What health, the page and the next change see of the step."""

        inventory = (await self.f3.async_health())["downgrade_inventory"]
        return {
            "pending": {name: count for name, count
                        in inventory["pending"].items() if count},
            "permanent": inventory["permanent_holds"],
            "ready": self.f3.readiness_state(),
            "faults": sorted(self.f3._readiness_faults),
            "counts": self.f3._unsettled_counts(),
            "listed": [item["child_id"]
                       for item in self.f3.reconciliation_page()["items"]],
            "offer": self.offer(child_id),
            "rows": self.own_rows(child_id),
            "tokens": self.hold_tokens(child_id),
            "decisions": len(self.decisions()),
            "outcome": self.f3.children.get(child_id).normalized_outcome,
        }

    async def course(self, make, value, first):
        """The release, two passes and a restart, and what each one showed."""

        await self.asyncTearDown()
        await self.asyncSetUp()
        child_id = await make()
        self.older(child_id, value)
        if first is None:
            sent = self.traffic()
            self.assertEqual(
                ("released", None), self.press(child_id, self.offer(child_id)))
            self.assertEqual(self.MARK, self.result(child_id))
        else:
            _child, status, _hold = await self.fails(first, child_id=child_id)
            sent = self.traffic()
            self.assertEqual("gone_unconfirmed", status)
            # Nothing is claimed, and nothing else is written over it.
            self.assertEqual(value, self.result(child_id))
        shown = [await self.seen(child_id)]
        for _ in range(2):
            await self.recover()
            shown.append(await self.seen(child_id))
        await self.restart()
        shown.append(await self.seen(child_id))
        self.assertEqual(sent, self.traffic())
        self.assertEqual([], shown[0]["faults"])
        self.assertEqual("no_hold", shown[0]["offer"]["reason"])
        return shown

    async def as_after_released(self, make, values):
        for value in values:
            released = await self.course(make, value, None)
            for first in ("after_state_replace", "the folder is not synced"):
                with self.subTest(old=value, first=first):
                    shown = await self.course(make, value, first)
                    if value == self.CLEANUP:
                        # Pending and listed until the next pass has ended it.
                        self.assertEqual(
                            {"parent_cleanup_pending": 1}, shown[0]["pending"])
                        self.assertEqual(1, len(shown[0]["listed"]))
                        shown[0].update(pending={}, listed=[])
                    self.assertEqual({}, released[0]["pending"])
                    self.assertEqual([], released[0]["listed"])
                    self.assertEqual(released, shown)
                    self.assertTrue(shown[-1]["ready"]["execution_ready"])

    async def test_a_verified_change_owes_nothing(self):
        await self.as_after_released(self.held, self.RESULTS)

    async def test_a_verified_change_with_a_retry_owes_nothing(self):
        await self.as_after_released(self.held, self.RETRIES)

    async def test_a_change_in_doubt_owes_nothing(self):
        await self.as_after_released(self.in_doubt, self.RETRIES)

    async def cleanup_mark_on_a_hold(self, gone="plan"):
        """The one way to it: two stops of the process, and "read again"."""

        task_id = await self._dispatch_helper_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        with patch.object(self.f3, "_execute_child", side_effect=_Stop), \
                self.assertRaises(_Stop):
            await self.recover()
        self.assertEqual(self.CLEANUP, self.result(child_id))
        self.assertFalse(self.f3.children.get(child_id).terminal)
        self._compose()
        state = self.f3.children.runtime(child_id)
        declaration = self.f3.children.declaration(child_id)
        with patch.object(self.f3, "_project", side_effect=_Stop), \
                self.assertRaises(_Stop):
            await self.f3.reconcile_child(
                child_id=child_id, action="rerun_observation",
                record_generation=state["record_generation"],
                prepared_hash=declaration["prepared_operation_hash"],
                hold_generation_binding="", authorized_principal=PRINCIPAL)
        if gone == "plan":
            self.plan_path(parent.plan_id).unlink()
        else:
            self.task_path(task_id).unlink()
        self._compose()
        self.clock[0] += timedelta(hours=24)
        self.assertEqual(self.CLEANUP, self.result(child_id))
        self.assert_held(child_id)
        return child_id

    async def test_a_cleanup_mark_on_a_hold_ends(self):
        for passes_first in (False, True):
            with self.subTest(a_pass_before_the_release=passes_first):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.cleanup_mark_on_a_hold()
                if passes_first:
                    # The step cannot free a hold, and says so.
                    await self.recover()
                    self.assertEqual(self.CLEANUP, self.result(child_id))
                    self.assertEqual(
                        ["recovery_child:" + child_id],
                        list(self.f3._readiness_faults))
                sent = self.traffic()
                _child, status, _hold = await self.fails(
                    "after_state_replace", child_id=child_id)
                self.assertEqual("gone_unconfirmed", status)
                self.assertEqual(self.CLEANUP, self.result(child_id))
                self.assertEqual({}, dict(self.f3._readiness_faults))
                await self.restart()
                self.assert_released(child_id)
                await self.recover()
                await self.recover()
                self.assert_released(child_id)
                self.assertNotEqual(self.CLEANUP, self.result(child_id))
                self.assertEqual([], self.f3.reconciliation_page()["items"])
                self.assertEqual(sent, self.traffic())

    # The next full pass writes the step's last audit entry as well.
    OWED = {"audit_tail_undelivered": 1, "parent_cleanup_pending": 1}

    async def released_without_its_task(self, first, **options):
        """The plan is there and can be read; only the task is gone."""

        child_id = await self.cleanup_mark_on_a_hold(gone="task")
        self.assertEqual(["task"], self.offer(child_id)["missing_records"])
        _child, status, hold = await self.fails(
            first, child_id=child_id, **options)
        self.assertEqual("gone_unconfirmed", status)
        self.assertEqual(self.CLEANUP, self.result(child_id))
        self.assertEqual({}, dict(self.f3._readiness_faults))
        return child_id, hold

    async def assert_the_cleanup_ended(self, child_id):
        self.assert_released(child_id)
        self.assertNotEqual(self.CLEANUP, self.result(child_id))
        seen = await self.seen(child_id)
        self.assertEqual(({}, []), (seen["pending"], seen["listed"]))

    async def test_without_its_task_the_next_pass_ends_the_cleanup(self):
        child_id, _hold = await self.released_without_its_task(
            "after_state_replace")
        sent = self.traffic()
        seen = await self.seen(child_id)
        self.assertEqual(self.OWED, seen["pending"])
        self.assertEqual([], seen["rows"])
        await self.recover()
        await self.assert_the_cleanup_ended(child_id)
        await self.restart()
        await self.assert_the_cleanup_ended(child_id)
        self.assertEqual(sent, self.traffic())

    async def test_without_its_task_the_cleanup_waits_for_the_plan(self):
        """A pass that cannot read the plan, or cannot even look at it."""

        for broken in (unreadable, out_of_reach):
            with self.subTest(plan=broken.__name__):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id, _hold = await self.released_without_its_task(
                    "after_state_replace")
                plan = self.plan_path(
                    self.f3.children.declaration(child_id)["plan_id"])
                locks = Path(self.f3.locks.state_path)
                sent, stored = self.traffic(), locks.read_bytes()
                with broken(plan, OSError(errno.EIO, "made up")):
                    try:
                        await self.recover()
                    except OSError:
                        # The look stops the whole pass; the next one is due.
                        self.assertIs(out_of_reach, broken)
                    self.assertEqual(self.CLEANUP, self.result(child_id))
                    self.assertEqual(
                        [] if broken is unreadable else ["recovery_pass"],
                        self.f3.readiness_state()["faults"])
                self.assertEqual(stored, locks.read_bytes())
                self.assertEqual(sent, self.traffic())
                seen = await self.seen(child_id)
                self.assertEqual(
                    {"parent_cleanup_pending": 1}
                    if broken is unreadable else self.OWED, seen["pending"])
                self.clock[0] += timedelta(seconds=300)
                await self.recover()
                await self.assert_the_cleanup_ended(child_id)
                self.assertTrue(self.f3.readiness_state()["execution_ready"])
                self.assertEqual(sent, self.traffic())

    async def test_without_its_task_no_pass_releases_the_old_rows(self):
        child_id, hold = await self.released_without_its_task(
            "the folder is not synced", power_cut=True)
        await self.restart()
        self.assertEqual(hold, self.own_rows(child_id))
        self.assertTrue(self.offer(child_id)["offered"])
        sent = self.traffic()
        for wait in (0, 300, 24 * 3600, 7 * 24 * 3600):
            for again in (self.recover, self.restart):
                with self.subTest(wait=wait, again=again.__name__):
                    self.clock[0] += timedelta(seconds=wait)
                    await again()
                    self.assertEqual(hold, self.own_rows(child_id))
                    self.assertTrue(self.offer(child_id)["offered"])
        self.assertEqual(1, len(self.decisions()))
        self.assertEqual(
            ("released", None), self.press(child_id, self.offer(child_id)))
        await self.recover()
        self.assert_released(child_id, decisions=2)
        self.assertEqual(sent, self.traffic())

    async def test_after_a_power_cut_it_is_offered_again(self):
        for make in (self.held, self.in_doubt):
            for value in (*self.RESULTS, *self.RETRIES):
                with self.subTest(make=make.__name__, old=value):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    child_id = await make()
                    self.older(child_id, value)
                    sent = self.traffic()
                    _child, status, hold = await self.fails(
                        "the folder is not synced", power_cut=True,
                        child_id=child_id)
                    self.assertEqual("gone_unconfirmed", status)
                    await self.restart()
                    for _ in range(2):
                        await self.recover()
                    self.assertEqual(hold, self.own_rows(child_id))
                    self.assert_held(child_id)
                    self.assertEqual(
                        ("released", None),
                        self.press(child_id, self.offer(child_id)))
                    self.assertEqual(self.MARK, self.result(child_id))
                    await self.recover()
                    self.assert_released(child_id, decisions=2)
                    self.assertEqual(sent, self.traffic())


without_inherited_tests(OldResultTests)


class InterruptedTests(_Script):
    """The process ends after one part. A start owes nothing and hides nothing."""

    async def stopped(self, after):
        child_id = await self.held()
        offer = self.offer(child_id)
        audit, children, locks = self.f3.service.audit, self.f3.children, self.f3.locks
        write, update = audit.write_batch, children.update_runtime
        release = locks.release_exact_conflict_hold

        def wrote(entries, **options):
            write(entries, **options)
            raise _Stop

        def updated(name, *, changes, **options):
            value = update(name, changes=changes, **options)
            if "selective_hold_tokens" in changes:
                raise _Stop
            return value

        def released(**options):
            release(**options)
            raise _Stop

        stop = {
            "the audit entry": patch.object(audit, "write_batch", wrote),
            "the tokens": patch.object(children, "update_runtime", updated),
            "the lock rows": patch.object(
                locks, "release_exact_conflict_hold", released),
        }[after]
        with stop, self.assertRaises(_Stop):
            self.press(child_id, offer)
        self.assertEqual(1, len(self.decisions()))
        return child_id

    async def test_before_the_lock_rows_went(self):
        for after in ("the audit entry", "the tokens"):
            with self.subTest(after=after):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.stopped(after)
                rows = self.own_rows(child_id)
                self.assertTrue(rows)
                await self.restart()
                await self.recover()
                # The decision was a person's: the server never finishes it.
                self.assertEqual(rows, self.own_rows(child_id))
                self.assert_held(child_id)
                self.assertEqual(
                    ("released", None), self.press(child_id, self.offer(child_id)))
                self.assert_released(child_id, decisions=2)

    async def test_after_the_lock_rows_went(self):
        child_id = await self.stopped("the lock rows")
        self.assertEqual([], self.own_rows(child_id))
        await self.restart()
        await self.recover()
        self.assert_released(child_id)

    async def test_rows_that_changed_are_never_taken_for_the_hold(self):
        """After the tokens went, only the step's own rows bring them back."""

        def one_gone(state, child_id):
            state["records"].remove(next(
                item for item in state["records"] if item.task_id == child_id))

        for name, edit in {
            "generation": lambda item: setattr(
                item, "generation", item.generation + 1),
            "mode": lambda item: setattr(
                item, "mode", "shared" if item.mode == "exclusive" else "exclusive"),
            "owner": lambda item: setattr(item, "owner_id", "x" * len(item.owner_id)),
            "a row is gone": None,
        }.items():
            with self.subTest(changed=name):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.stopped("the tokens")
                if edit is None:
                    self.f3.locks._transact(
                        lambda state: (one_gone(state, child_id), True))
                else:
                    self.edit_rows(child_id, edit)
                rows = self.own_rows(child_id)
                await self.restart()
                await self.recover()
                self.assertEqual(rows, self.own_rows(child_id))
                self.assertFalse(self.offer(child_id)["offered"])


class UndoTests(undo._Undo, _Release):
    """An undo is never released this way, whatever its result was."""

    stopped_at = undo.MarkedUndoTests.stopped_at

    async def undo_without_its_plan(self, step):
        plan_id, _task_id, declaration = await self.stopped_at(step)
        child_id = declaration["child_id"]
        for path in (self.root / "plans").rglob(f"{plan_id}.json"):
            path.unlink()
        await self.restart_runtime()
        for _ in range(3):
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")
        self.assertTrue(self.own_rows(child_id))
        self.assertFalse(self.offer(child_id)["offered"])
        get = self.runtime.children.get

        def verified(name):
            record = get(name)
            if name == child_id and record is not None:
                record.normalized_outcome = "succeeded_verified"
            return record

        with patch.object(self.runtime.children, "get", verified):
            self.assert_not_offered(child_id, "undo_not_ruled_out")

    async def test_the_first_step_of_an_undo(self):
        await self.undo_without_its_plan(1)

    async def test_the_second_step_of_an_undo(self):
        await self.undo_without_its_plan(2)


without_inherited_tests(UndoTests)


class AddonRestartTests(unpromoted._Unpromoted, _Release):
    async def test_a_verified_restart_without_its_plan(self):
        self.lifecycle.mode = "success"
        plan = await self._grant(await self.service.create_addon_restart_plan(
            addon_slug="local_test_addon"))
        with patch.object(self.runtime.locks, "release", return_value=None):
            result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        (declaration,) = self.runtime.children.declarations_for_task(
            result["task_id"])
        child_id = declaration["child_id"]
        for path in Path(self.temp.name).rglob(plan["plan_id"] + ".json"):
            path.unlink()
        self.clock.advance(hours=48)
        self.restart()
        await self.runtime.recover_once("startup")
        await self.sweeps(3)
        # 24 hours end no verified add-on restart; only this release does.
        self.assertTrue(self.own_rows(child_id))
        await self.assert_old_actions_do_not_release(child_id)
        sends = self.lifecycle.dispatch_count
        self.assertEqual(
            ("released", None), self.press(child_id, self.offer(child_id)))
        await self.sweeps(2)
        self.assertEqual(sends, self.lifecycle.dispatch_count)
        self.assert_released(child_id)


without_inherited_tests(AddonRestartTests)


class OwnRestartTests(timed._Own, _Release):
    async def test_the_restart_of_this_add_on(self):
        service = await self.started(self.lifecycle())
        self.own_runtime = service.f3_runtime
        plan = await self.grant(
            service, await service.create_addon_restart_plan(addon_slug="self"))
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        (declaration,) = self.f3.children.declarations_for_task(result["task_id"])
        child_id = declaration["child_id"]

        def again():
            process = self.service(self.lifecycle("synthetic-process-two"))
            self.own_runtime = process.f3_runtime
            return process

        again()
        lease = max(
            datetime.fromisoformat(row["lease_expires_at"])
            for row in self.own_rows(child_id))
        self.clock.advance(seconds=(lease - self.clock()).total_seconds() + 1)
        # The new process proves the restart and stops before it frees the lock.
        with patch.object(self.f3.locks, "release", side_effect=_Stop), \
                self.assertRaises(_Stop):
            await self.f3.recover_once("startup")
        self.assertEqual(
            "succeeded_verified", self.f3.children.get(child_id).normalized_outcome)
        root = Path(self.f3.children.root).parent.parent
        for path in root.rglob(plan["plan_id"] + ".json"):
            path.unlink()
        service = again()
        await self.f3.recover_once("startup")
        self.clock.advance(hours=2)
        await self.f3.recover_once("periodic")
        self.assert_not_offered(child_id, "parent_active")
        for _ in range(3):
            self.clock.advance(hours=2)
            await service.reconcile_execution_tasks()
            await self.f3.recover_once("periodic")
        self.assertTrue(self.own_rows(child_id))
        # The hold no other action ends keeps this server from working at all.
        fault = f"recovery_child:{child_id}"
        self.assertEqual([fault], list(self.f3._readiness_faults))
        posts = list(self.supervisor.posts)
        self.assertEqual(
            ("released", None), self.press(child_id, self.offer(child_id)))
        # The step's own fault goes at once; the start ends with the next pass.
        self.assertEqual({}, dict(self.f3._readiness_faults))
        for _ in range(2):
            self.clock.advance(seconds=301)
            await self.f3.recover_once("periodic")
        self.assert_released(child_id)
        self.assertEqual(posts, self.supervisor.posts)


without_inherited_tests(OwnRestartTests)


class _Reload(set_aside._SetAside, timed.settlement._OperationalChild):
    def create(self, service):
        return service.create_reload_plan(reload_target="automation")


class SetAsideTests(_Reload, _Release):
    """A set-aside change needs its rows as proof at the next start."""

    async def test_the_hold_of_a_change_that_is_set_aside(self):
        await self.make()
        for which in ("plan", "task"):
            for damage in ("corrupt", "wrong identity"):
                with self.subTest(which=which, damage=damage):
                    root = self.damaged_copy(
                        which, damage, change=self.held_as_the_product_does)
                    self.at(self.sent_at + timedelta(hours=1))
                    service = self.start(root)
                    self.own_runtime = service.f3_runtime
                    self.assertTrue(self.own_rows(self.child_id))
                    self.assert_not_offered(self.child_id, "set_aside")
                    self.assertTrue(self.reserved(service))
                    page = self.f3.reconciliation_page()
                    (item,) = page["items"]
                    self.assertEqual(self.child_id, item["child_id"])
                    self.assertIn("set aside", item["hold_note"])
                    self.assertIn(
                        "ends by itself 24 hours after", item["hold_note"])


without_inherited_tests(SetAsideTests)


class ListTests(_Script):
    async def test_the_list_says_when_there_are_more(self):
        child_id = await self.held()
        (item,) = self.f3.reconciliation_page()["items"]
        with patch.object(
            self.f3, "_run_reconciliation_steps",
            side_effect=lambda **options: [item] * options["limit"],
        ):
            page = self.f3.reconciliation_page()
        limit = runtime_module.RECONCILIATION_LIST_LIMIT
        self.assertEqual((limit, True), (len(page["items"]), page["more"]))
        with patch.object(runtime_module, "RECONCILIATION_LIST_LIMIT", 1):
            page = self.f3.reconciliation_page()
        self.assertEqual(([child_id], False), (
            [value["child_id"] for value in page["items"]], page["more"]))

    async def test_a_hold_beyond_the_limit_is_counted(self):
        child_id = await self.held()
        task_id = self.f3.children.declaration(child_id)["public_task_id"]
        self.task_path(task_id).unlink()
        await self.restart()
        with patch.object(runtime_module, "RECONCILIATION_LIST_LIMIT", 0):
            self.assertEqual(
                {"items": [], "more": True}, self.f3.reconciliation_page())
        # Its own page is there although the list ends before it.
        self.assertEqual(
            child_id, self.f3.reconciliation_item(child_id)["child_id"])

    async def test_a_hold_whose_step_record_cannot_be_read(self):
        child_id = await self.held()
        task_id = self.f3.children.declaration(child_id)["public_task_id"]
        self.task_path(task_id).unlink()
        await self.restart()
        with patch.object(
            self.f3.children, "declaration",
            side_effect=runtime_module.ExecutionRecordCorrupt("synthetic"),
        ):
            (item,) = self.f3.reconciliation_page()["items"]
            self.assertEqual(item, self.f3.reconciliation_item(child_id))
            self.assertEqual("unreadable", item["state"])
            self.assertIn("could not be read", item["hold_note"])
            self.assertEqual(
                [row["key"] for row in self.own_rows(child_id)],
                item["selective_hold_keys"])
            self.assert_not_offered(child_id, "records_unreadable")

    async def test_an_item_is_the_one_of_the_list(self):
        child_id = await self.held()
        (listed,) = self.f3.reconciliation_page()["items"]
        self.assertEqual(listed, self.f3.reconciliation_item(child_id))
        self.assertEqual([listed], self.f3._reconciliation_items())

    async def test_ids_that_lead_to_nothing(self):
        await self.held()
        for name in ("0" * 64, "0" * 32, "", "../x", "F" * 64):
            with self.subTest(name=name):
                self.assertIsNone(self.f3.reconciliation_item(name))

    async def test_a_step_without_a_hold_keeps_its_page(self):
        task_id = await self._dispatch_script_observing(failed_reads=50)
        (declaration,) = self.f3.children.declarations_for_task(task_id)
        (listed,) = self.f3.reconciliation_page()["items"]
        self.assertEqual(declaration["child_id"], listed["child_id"])
        self.assertEqual(
            listed, self.f3.reconciliation_item(declaration["child_id"]))
        self.assertNotIn("hold_note", listed)

    async def test_only_holds_of_these_steps_are_added(self):
        """Fan, power and device holds have their own pages."""

        child_id = await self.held()
        self.task_path(
            self.f3.children.declaration(child_id)["public_task_id"]).unlink()
        await self.restart()
        (row,) = self.f3.locks.records()
        for name, changed in (
            ("an ordinary row", {"conflict_hold": False}),
            ("a hold of another kind", {"task_id": "f" * 32}),
        ):
            other = type(row).from_dict({**row.to_dict(), **changed})
            with self.subTest(name), patch.object(
                self.f3.locks, "records", return_value=(other,)
            ):
                self.assertEqual(
                    {"items": [], "more": False}, self.f3.reconciliation_page())

    async def test_a_hold_is_shown_whatever_the_list_leaves_out(self):
        child_id = await self.held()
        declaration = self.f3.children.declaration(child_id)
        kept = self.f3.children.runtime

        def item(**options):
            return self.f3._run_reconciliation_steps(
                declarations=(declaration,), **options)

        with self.subTest("ended and nothing is owed"), patch.object(
            self.f3.children, "runtime",
            lambda name: {**kept(name), "selective_hold_tokens": []},
        ), patch.object(
            self.f3, "_orphan_cleanup_pending", return_value=False
        ), patch.object(self.f3, "_undo_may_hold", return_value=False):
            self.assertEqual([], item())
            self.assertEqual(1, len(item(keep_all=True)))
            self.assertEqual(
                child_id, self.f3.reconciliation_item(child_id)["child_id"])
        with self.subTest("it never started"), patch.object(
            self.f3.children, "get", return_value=None
        ), patch.object(self.f3.locks, "records", return_value=()), patch.object(
            self.f3, "_orphaned_child_state", return_value=("terminal", None)
        ):
            self.assertEqual([], item())
            self.assertEqual(1, len(item(keep_all=True)))

    async def test_a_page_that_fails_is_a_fault_of_the_server(self):
        child_id = await self.held()
        for name, call in (
            ("the list", self.f3.reconciliation_page),
            ("one item", lambda: self.f3.reconciliation_item(child_id)),
        ):
            with self.subTest(name):
                self.f3._readiness_faults.clear()
                self.f3._readiness_fault_categories.clear()
                with patch.object(
                    self.f3.locks, "records",
                    side_effect=LockStorageError("synthetic"),
                ), self.assertRaises(LockStorageError):
                    call()
                self.assertEqual(
                    ["reconciliation"], list(self.f3._readiness_faults))

    async def test_a_damaged_step_without_a_hold_is_not_absent(self):
        task_id = await self._dispatch_script_observing(failed_reads=50)
        (declaration,) = self.f3.children.declarations_for_task(task_id)
        corrupt = runtime_module.ExecutionRecordCorrupt("synthetic")
        with patch.object(self.f3.children, "get", side_effect=corrupt), \
                patch.object(self.f3.children, "declaration", side_effect=corrupt), \
                self.assertRaises(runtime_module.ExecutionRecordCorrupt):
            self.f3.reconciliation_item(declaration["child_id"])

    async def test_a_step_of_no_listed_task(self):
        task_id = await self._dispatch_script_observing(failed_reads=50)
        (declaration,) = self.f3.children.declarations_for_task(task_id)
        with patch.object(
            self.service.task_repository, "f3_task_ids", return_value=()
        ):
            self.assertIsNone(
                self.f3.reconciliation_item(declaration["child_id"]))


if __name__ == "__main__":
    unittest.main()
