"""HAMCP-878: what the release takes for gone, and what for the change's own.

A record is gone only when its folders could be listed and name it nowhere. A
record that is still stored must be the one the step declares. Both are looked
at again when the button is pressed.

Every failure of the disk here is synthetic.
"""

from __future__ import annotations

from datetime import timedelta
import errno
import json
import unittest
from unittest.mock import patch

from tests import test_hamcp797_missing_plan_undo as undo
from tests import test_hamcp878_release_page as pages
from tests import test_hamcp878_release_without_plan as release
from tests.hamcp878_fixtures import GONE, MIDDLE, OPENING, FailedListing

from ha_mcp_engineering.approval_web import _HOLD_REFUSALS
from ha_mcp_engineering.f3_runtime import runtime as runtime_module

FAILURES = [
    (how, number)
    for how in (OPENING, MIDDLE) for number in (errno.EIO, errno.EACCES)
] + [(GONE, errno.ENOENT)]
ABSENT = "No governance record of this kind has this identifier."
OTHER_ID = "0123456789abcdef" * 2


class _Records(release._Script):
    """One hold; its plan or its task is gone, as each test wants."""

    async def ready(self, timed=False):
        if timed:
            await self.timed_hold()
        else:
            self.child_id = await self.held_by_two_keys(())
            self.plan, self.plan_data = self.plan_file
        declaration = self.f3.children.declaration(self.child_id)
        self.plan_id = declaration["plan_id"]
        self.task_id = declaration["public_task_id"]
        self.task = self.task_path(self.task_id)
        self.task_data = self.task.read_bytes()

    async def timed_hold(self):
        """Sent 24 hours ago, never confirmed, and never an undo."""

        self.child_id, parent = await self._strand(
            await self._dispatch_helper_observing(failed_reads=50))
        self.plan = self.plan_path(parent.plan_id)
        self.plan_data = self.plan.read_bytes()
        with patch.object(runtime_module, "_NEVER_AN_UNDO_CAPABILITIES", frozenset()):
            self.plan.unlink()
            await self.recover()
        self.assert_held(self.child_id)
        self.clock[0] = self.f3._committed_at(
            self.f3.children.get(self.child_id)) + timedelta(hours=24)

    def only(self, *stored):
        """Of the plan and the task just these are stored."""

        for name, path, data in (
            ("plan", self.plan, self.plan_data), ("task", self.task, self.task_data),
        ):
            path.write_bytes(data) if name in stored else path.unlink(missing_ok=True)

    def folders(self):
        plans, tasks = self.service.repository, self.service.task_repository
        return {
            "plan quarantine": (plans.quarantine, "plan"),
            "operational plan quarantine": (plans.operational_quarantine, "plan"),
            "task folder": (tasks.root, "task"),
            "task quarantine": (tasks.quarantine, "task"),
        }

    def assert_refused(self, offer, reason):
        """No offer now, and the button of an earlier good page is refused."""

        self.assert_not_offered(self.child_id, reason)
        before = self.store_bytes()
        self.assertEqual(("refused", reason), self.press(self.child_id, offer))
        self.assertEqual(before, self.store_bytes())
        self.assertEqual([], self.decisions())


release.without_inherited_tests(_Records)


class AbsenceTests(_Records):
    async def test_a_folder_that_cannot_be_listed_proves_nothing(self):
        await self.ready()
        for name, (folder, record) in self.folders().items():
            for both in (False, True):
                self.only(*({"plan", "task"} - {record} if not both else ()))
                for how, number in FAILURES:
                    with self.subTest(
                        folder=name, how=how, error=errno.errorcode[number],
                        both_gone=both,
                    ):
                        offer = self.offer(self.child_id)
                        self.assertTrue(offer["offered"], offer)
                        listing = FailedListing(folder, how, number=number)
                        with patch("os.scandir", listing):
                            self.assert_refused(offer, "records_unreadable")
                        self.assertTrue(listing.failed)
                        self.assertEqual(offer, self.offer(self.child_id))
        self.assertEqual(
            ("released", None), self.press(self.child_id, offer))
        self.assert_released(self.child_id)

    async def test_a_copy_the_first_look_did_not_see(self):
        """The lookup's own listing failed; the next one shows a name."""

        await self.ready()
        folders = self.folders()
        plan, task = self.plan_id, self.task_id
        for record, place, name in (
            ("plan", "plan quarantine", f"{plan}.7.corrupt"),
            ("plan", "operational plan quarantine", f"{plan}.7.corrupt"),
            ("task", "task folder", f"{OTHER_ID}.{task}.json"),
            ("task", "task folder", f"{plan}.{OTHER_ID}.json"),
            ("task", "task quarantine", f"{OTHER_ID}.{task}.7.corrupt"),
            ("task", "task quarantine", f"{plan}.{OTHER_ID}.7.corrupt"),
        ):
            self.only(*({"plan", "task"} - {record}))
            offer = self.offer(self.child_id)
            path = folders[place][0] / name
            with self.subTest(place=place, name=name), patch.object(
                self.f3, "_missing_sources", return_value=frozenset({record})
            ):
                self.assertTrue(self.offer(self.child_id)["offered"])
                path.write_text("{}")
                try:
                    self.assert_refused(offer, "records_unreadable")
                finally:
                    path.unlink()

    async def test_names_of_other_records_do_not_matter(self):
        await self.ready()
        self.only()
        for folder, _record in self.folders().values():
            (folder / f"{OTHER_ID}.{'f' * 32}.7.corrupt").write_text("{}")
        self.assertTrue(self.offer(self.child_id)["offered"])

    async def test_nothing_is_listed_while_both_records_are_stored(self):
        await self.ready()
        self.only("plan", "task")
        with patch.object(
            self.f3, "absence_is_proven", side_effect=AssertionError
        ):
            self.assert_not_offered(self.child_id, "records_exist")


class ForeignRecordTests(_Records):
    """A valid record that is not the declared one, under its file name."""

    async def foreign(self):
        """By name: what is stored, and that other content."""

        other = await self._script_plan()
        stored = json.loads(self.plan_data)
        late = {**stored, "expires_at": "2031-01-01T00:00:00+00:00"}
        text = self.task_data.decode()
        plan_hash = json.loads(text)["plan_hash"]
        return {
            "another plan": (
                "plan", self.plan_path(other["plan_id"]).read_bytes()),
            "the plan, changed": ("plan", json.dumps(late).encode()),
            "the task of a changed plan": (
                "task", text.replace(plan_hash, "e" * 64).encode()),
        }

    async def test_put_in_place_before_and_after_the_page(self):
        for timed in (False, True):
            await self.asyncTearDown()
            await self.asyncSetUp()
            await self.ready(timed)
            own = {"plan": self.plan, "task": self.task}
            for name, (record, data) in (await self.foreign()).items():
                with self.subTest(timed=timed, record=name):
                    self.only(record)
                    offer = self.offer(self.child_id)
                    self.assertEqual(
                        "unconfirmed_24h" if timed else "verified", offer["proof"])
                    own[record].write_bytes(data)
                    # The reader takes it: only the comparison refuses.
                    store = (self.service.repository if record == "plan"
                             else self.service.task_repository)
                    self.assertIsNotNone(store.read_for_inspection(
                        self.plan_id if record == "plan" else self.task_id))
                    self.assert_refused(offer, "records_differ")
                    self.only(record)
                    self.assertEqual(offer, self.offer(self.child_id))
            for record in own:
                with self.subTest(timed=timed, own=record):
                    self.only(record)
                    self.assertTrue(self.offer(self.child_id)["offered"])
            self.assertEqual(
                ("released", None),
                self.press(self.child_id, self.offer(self.child_id)))
            self.assert_released(self.child_id)

    async def test_a_task_that_names_another_change(self):
        """Its file name tells already; no lookup takes it for this task."""

        await self.ready()
        text = self.task_data.decode()
        for name, old in (("plan", self.plan_id), ("task", self.task_id)):
            with self.subTest(other=name):
                self.only("task")
                offer = self.offer(self.child_id)
                self.task.write_text(text.replace(old, OTHER_ID))
                self.assertFalse(self.offer(self.child_id)["offered"])
                before = self.store_bytes()
                self.assertEqual("refused", self.press(self.child_id, offer)[0])
                self.assertEqual(before, self.store_bytes())
                self.assertEqual([], self.decisions())

    async def test_each_part_of_a_record_alone(self):
        await self.ready()
        declaration = self.f3.children.declaration(self.child_id)
        for stored, part in (
            ("plan", "plan_id"), ("plan", "plan_hash"),
            ("task", "public_task_id"), ("task", "plan_id"), ("task", "plan_hash"),
        ):
            self.only(stored)
            store = (self.service.repository if stored == "plan"
                     else self.service.task_repository)
            record = store.read_for_inspection(
                self.plan_id if stored == "plan" else self.task_id)
            missing = frozenset({"plan", "task"} - {stored})
            with self.subTest(stored=stored, part=part), patch.object(
                store, "read_for_inspection", return_value=record
            ):
                self.assertFalse(
                    self.f3._surviving_records_differ(declaration, missing))
                self.assertTrue(self.f3._surviving_records_differ(
                    {**declaration, part: "d" * len(declaration[part])}, missing))

    async def test_a_record_that_goes_away_while_it_is_read(self):
        await self.ready()
        for stored, store in (
            ("plan", self.service.repository), ("task", self.service.task_repository),
        ):
            self.only(stored)
            offer = self.offer(self.child_id)
            missing = frozenset({"plan", "task"} - {stored})
            with self.subTest(stored=stored), patch.object(
                self.f3, "_missing_sources", return_value=missing
            ), patch.object(store, "read_for_inspection", return_value=None):
                self.assert_refused(offer, "records_unreadable")

    async def test_the_page_says_why(self):
        await self.ready()
        self.only("plan")
        self.plan.write_bytes((await self.foreign())["another plan"][1])
        offer = self.offer(self.child_id)
        self.assertEqual("records_differ", offer["reason"])
        self.assertEqual(
            "A stored record does not belong to this change.",
            _HOLD_REFUSALS["records_differ"])


class RecordPageTests(pages._Panel, _Records):
    """HAMCP-900: "does not exist" is said only when it is proven."""

    async def looked_up(self, client, kind, record_id):
        answer = await client.get(f"/records/{kind}/{record_id}")
        if answer.status_code == 503:
            self.assertIn("<h1>Record could not be read</h1>", answer.text)
            self.assertNotIn(ABSENT, answer.text)
        elif answer.status_code == 404:
            self.assertIn(ABSENT, answer.text)
        self.assertNotIn("<form", answer.text)
        return answer.status_code

    async def test_a_folder_that_cannot_be_listed(self):
        await self.ready()
        self.only()
        client = self.panel()
        records = {"plan": ("change_plan", self.plan_id),
                   "task": ("execution_task", self.task_id)}
        for name, (folder, record) in self.folders().items():
            for how, number in FAILURES:
                with self.subTest(
                    folder=name, how=how, error=errno.errorcode[number]
                ):
                    self.assertEqual(
                        404, await self.looked_up(client, *records[record]))
                    listing = FailedListing(folder, how, number=number)
                    with patch("os.scandir", listing):
                        self.assertEqual(
                            503, await self.looked_up(client, *records[record]))
                    self.assertTrue(listing.failed)

    async def test_without_the_runtime_nothing_is_proven(self):
        await self.ready()
        self.only()
        client = self.panel()
        with patch.object(self.service, "f3_runtime", None):
            for record in (("change_plan", self.plan_id),
                           ("execution_task", self.task_id)):
                with self.subTest(kind=record[0]):
                    self.assertEqual(503, await self.looked_up(client, *record))

    async def test_the_refusal_is_shown_on_the_page_of_the_step(self):
        await self.ready()
        self.only("plan")
        client = self.panel()
        _page, found = await self.show(client, self.child_id)
        self.assertIn(pages.ACTION, found)
        self.plan.write_bytes(json.dumps({
            **json.loads(self.plan_data),
            "expires_at": "2031-01-01T00:00:00+00:00"}).encode())
        before = self.store_bytes()
        answer = await self.send(client, self.child_id, found[pages.ACTION])
        self.assertEqual(409, answer.status_code)
        self.assertIn(_HOLD_REFUSALS["records_differ"], answer.text)
        self.assertEqual(before, self.store_bytes())
        page, found = await self.show(client, self.child_id)
        self.assertNotIn(pages.ACTION, found)
        self.assertIn(_HOLD_REFUSALS["records_differ"], page)


class UnreadableStepTests(pages._Panel, _Records):
    """One damaged step record does not take the whole list away."""

    async def two_holds(self):
        """The step that will be damaged, and a healthy hold beside it."""

        await self.ready()
        other, plan = await self.finished_script()
        plan.unlink()
        await self.recover()
        self.assert_held(other)
        self.only("task")
        self.assertEqual(
            {self.child_id, other},
            {item["child_id"] for item in self.f3.reconciliation_page()["items"]})
        return other

    def step_file(self, child_id):
        return self.f3.children._path(child_id)

    async def test_the_other_holds_stay_listed(self):
        other = await self.two_holds()
        healthy = self.f3.reconciliation_item(other)
        path = self.step_file(self.child_id)
        data = path.read_bytes()
        path.unlink()
        with self.subTest("its file is gone"):
            self.assertEqual(
                {self.child_id: "unreadable", other: healthy["state"]},
                {item["child_id"]: item["state"]
                 for item in self.f3.reconciliation_page()["items"]})
        path.write_bytes(data)
        self.f3._readiness_faults.clear()
        path.write_text("{")
        before = self.store_bytes()
        page = self.f3.reconciliation_page()
        items = {item["child_id"]: item for item in page["items"]}
        self.assertEqual({self.child_id, other}, set(items))
        self.assertFalse(page["more"])
        self.assertEqual(healthy, items[other])
        self.assertEqual("unreadable", items[self.child_id]["state"])
        self.assertIn("could not be read", items[self.child_id]["hold_note"])
        self.assertEqual(["reconciliation"], list(self.f3._readiness_faults))
        self.assertFalse(self.f3.readiness_state()["execution_ready"])
        client = self.panel()
        listed = await client.get("/f3")
        self.assertEqual(200, listed.status_code)
        self.assertIn(self.child_id, listed.text)
        self.assertIn(other, listed.text)
        _page, found = await self.show(client, self.child_id)
        self.assertEqual({}, found)
        self.assertEqual(before, self.store_bytes())
        self.assert_not_offered(self.child_id, "records_unreadable")
        self.assertEqual(
            ("released", None), self.press(other, self.offer(other)))

    async def test_everybody_else_still_stops(self):
        await self.two_holds()
        self.step_file(self.child_id).write_text("{")
        for name, call in (
            ("the items of health", self.f3.reconciliation_items),
            ("the steps", self.f3._run_reconciliation_steps),
        ):
            with self.subTest(name), self.assertRaises(
                runtime_module.ExecutionRecordCorrupt
            ):
                call()

    async def test_a_damaged_step_without_a_hold_stops_the_list(self):
        await self.two_holds()
        task_id = await self._dispatch_script_step()
        (declaration,) = self.f3.children.declarations_for_task(task_id)
        self.step_file(declaration["child_id"]).write_text("{")
        with self.assertRaises(runtime_module.ExecutionRecordCorrupt):
            self.f3.reconciliation_page()

    async def _dispatch_script_step(self):
        """One more finished step, of another change, that holds nothing."""

        (held,) = {row.task_id for row in self.f3.locks.records()
                   if row.key == self.SCRIPT_KEY}
        self.press(held, self.offer(held))
        plan = await self._script_plan()
        await self.approve(plan)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        return result["task_id"]


class DamagedSiblingTests(undo._Undo, release._Release):
    """The other step of an undo cannot be read; the healthy one stays."""

    stopped_at = undo.MarkedUndoTests.stopped_at

    async def test_the_healthy_step_is_listed(self):
        """No record names its rows, so the page asks for its change."""

        _plan_id, task_id, declaration = await self.stopped_at(2)
        child_id = declaration["child_id"]
        await self.restart_runtime()
        self.clock[0] += timedelta(seconds=301)
        await self.f3.recover_once("periodic")
        steps = self.f3.children
        self.assertTrue(steps.get(child_id).terminal)
        first = next(
            item["child_id"] for item in steps.declarations_for_task(task_id)
            if item["child_id"] != child_id and steps.get(item["child_id"]))
        rows, kept = self.f3.locks.records(), steps.runtime
        both = (*rows, *(type(row).from_dict({
            **row.to_dict(), "task_id": first, "key": f"script:other_{number}"})
            for number, row in enumerate(rows)))
        no_hold = tuple(type(row).from_dict({
            **row.to_dict(), "conflict_hold": False}) for row in rows)
        steps._path(first).write_text("{")

        def no_tokens(name):
            return {**kept(name), "selective_hold_tokens": []}

        def ids():
            return {item["child_id"]: item["state"]
                    for item in self.f3.reconciliation_page()["items"]}

        with patch.object(steps, "runtime", no_tokens), patch.object(
            self.f3, "_orphan_cleanup_pending", return_value=False
        ):
            with self.subTest("the damaged one has a hold"), patch.object(
                self.f3.locks, "records", return_value=both
            ):
                listed = ids()
                self.assertEqual("unreadable", listed[first])
                self.assertIn(child_id, listed)
                self.assertNotEqual("unreadable", listed[child_id])
                self.assertEqual(
                    ["reconciliation"], list(self.f3._readiness_faults))
            with self.subTest("its own page, with a lock that is no hold"), \
                    patch.object(self.f3.locks, "records", return_value=no_hold):
                self.f3._readiness_faults.clear()
                self.assertEqual(
                    child_id, self.f3.reconciliation_item(child_id)["child_id"])
                self.assertEqual(
                    ["reconciliation"], list(self.f3._readiness_faults))
            with self.subTest("everybody else"), self.assertRaises(
                runtime_module.ExecutionRecordCorrupt
            ):
                self.f3._undo_may_hold(child_id, health_data=None)


release.without_inherited_tests(DamagedSiblingTests)


if __name__ == "__main__":
    unittest.main()
