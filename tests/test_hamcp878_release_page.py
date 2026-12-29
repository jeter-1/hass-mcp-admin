"""HAMCP-878: the panel's page for a hold whose plan or task is gone.

The real panel over the real runtime. The page offers the release only when
the runtime does, binds the click to what it showed, and says afterwards what
is stored.
"""

from __future__ import annotations

import errno
import html
import re
import unittest
from unittest.mock import patch

import httpx

from tests import test_hamcp777_set_aside_steps as set_aside
from tests import test_hamcp878_release_without_plan as release
from tests.approval_identity_support import admin_verifier
from tests.test_hamcp937_passing_read_error import out_of_reach

from ha_mcp_engineering.approval_web import (
    _HOLD_REFUSALS, create_approval_application)
from ha_mcp_engineering.f3.locks import LockStorageError
from ha_mcp_engineering.f3_runtime import runtime as runtime_module

ACTION = "release_hold_without_plan"
OFFER = "Release this lock"
ASKED_NOTHING = "Home Assistant was not asked."
STILL_UNKNOWN = "The result of this change is still unknown."
HEADERS = {
    "X-Ingress-Path": "/api/hassio_ingress/testtoken123",
    "X-Remote-User-Id": "ha-user-1",
}


class _Shim:
    def __init__(self, service):
        self.service = service

    def require(self):
        return self.service


def forms(page):
    """The fields of each form, by its action."""

    found = {}
    for text in re.findall(r"<form.*?</form>", page, re.S):
        fields = {
            name: html.unescape(value) for name, value in
            re.findall(r'name="([^"]+)" value="([^"]*)"', text)
        }
        found[fields["action"]] = fields
    return found


class _Panel(release._Release):
    def panel(self, service=None):
        """One panel; it keeps its one-time tokens as long as it runs."""

        app = create_approval_application(
            _Shim(service or self.service), administrator_verifier=admin_verifier())
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 12345)),
            base_url="http://panel.invalid", headers=HEADERS)
        self.addAsyncCleanup(client.aclose)
        return client

    async def show(self, client, child_id):
        answer = await client.get(f"/f3/{child_id}")
        self.assertEqual(200, answer.status_code, answer.text[-600:])
        return answer.text, forms(answer.text)

    async def send(self, client, child_id, form):
        return await client.post(f"/f3/{child_id}/reconcile", data=form)


class ReleasePageTests(_Panel, release._Script):
    async def with_its_records(self):
        """A sent step that is listed and has its plan and its task."""

        task_id = await self._dispatch_script_observing(failed_reads=50)
        (declaration,) = self.f3.children.declarations_for_task(task_id)
        child_id = declaration["child_id"]
        self.assertEqual("records_exist", self.offer(child_id)["reason"])
        return child_id

    async def test_the_release_is_offered_and_done(self):
        child_id = await self.held()
        client = self.panel()
        self.assertIn(child_id, (await client.get("/f3")).text)
        page, found = await self.show(client, child_id)
        self.assertIn(OFFER, page)
        self.assertIn("The result of this change was verified before.", page)
        self.assertIn(ASKED_NOTHING, page)
        self.assertNotIn(STILL_UNKNOWN, page)
        self.assertEqual(
            {"csrf", "record_generation", "prepared_hash", "action"},
            set(found[ACTION]))
        # What the click is bound to besides stays in the server.
        self.assertNotIn(self.offer(child_id)["rows_hash"], page)
        answer = await self.send(client, child_id, found[ACTION])
        self.assertEqual(200, answer.status_code)
        self.assertIn("<h1>Lock released</h1>", answer.text)
        self.assertIn(ASKED_NOTHING, answer.text)
        self.assertNotIn(STILL_UNKNOWN, answer.text)
        self.assert_released(child_id)
        self.assertIn(
            "No unresolved F3 executions or holds.", (await client.get("/f3")).text)
        self.assertEqual(404, (await client.get(f"/f3/{child_id}")).status_code)
        with self.subTest("the same form once more"):
            again = await self.send(client, child_id, found[ACTION])
            self.assertEqual(400, again.status_code)
            self.assertEqual(1, len(self.decisions()))

    async def test_a_result_in_doubt_is_said_before_and_after(self):
        task_id = await self._dispatch_helper_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        with patch.object(runtime_module, "_NEVER_AN_UNDO_CAPABILITIES", frozenset()):
            self.plan_path(parent.plan_id).unlink()
            await self.recover()
        client = self.panel()
        day = self.f3._committed_at(
            self.f3.children.get(child_id)) + release.timedelta(hours=24)
        self.clock[0] = day - release.timedelta(seconds=1)
        page, found = await self.show(client, child_id)
        self.assertNotIn(ACTION, found)
        self.assertIn(html.escape(_HOLD_REFUSALS["not_proven"]), page)
        self.clock[0] = day
        page, found = await self.show(client, child_id)
        self.assertIn("This change was sent more than 24 hours ago.", page)
        self.assertIn(STILL_UNKNOWN, page)
        answer = await self.send(client, child_id, found[ACTION])
        self.assertEqual(200, answer.status_code)
        self.assertIn(ASKED_NOTHING, answer.text)
        self.assertIn(STILL_UNKNOWN, answer.text)
        self.assert_released(child_id)

    async def test_nothing_new_where_the_records_exist(self):
        child_id = await self.with_its_records()
        page, found = await self.show(self.panel(), child_id)
        self.assertNotIn(OFFER, page)
        self.assertNotIn("cannot be released without the plan", page)
        self.assertNotIn(ACTION, found)
        self.assertTrue(found)

    async def test_a_press_the_page_did_not_offer(self):
        """A form made up from the page's own fields is refused."""

        child_id = await self.with_its_records()
        client = self.panel()
        _page, found = await self.show(client, child_id)
        before = self.store_bytes()
        with patch.object(
            self.f3, "release_hold_without_plan", side_effect=AssertionError
        ):
            answer = await self.send(
                client, child_id, {**next(iter(found.values())), "action": ACTION})
        self.assertEqual(400, answer.status_code)
        self.assertEqual(before, self.store_bytes())

    async def test_the_row_changed_after_the_page(self):
        child_id = await self.held()
        client = self.panel()
        _page, found = await self.show(client, child_id)
        self.edit_rows(child_id, lambda item: setattr(
            item, "acquired_at", release._earlier(item.acquired_at)))
        before = self.store_bytes()
        answer = await self.send(client, child_id, found[ACTION])
        self.assertEqual(409, answer.status_code)
        self.assertIn("<h1>Release refused</h1>", answer.text)
        self.assertIn("Nothing was changed.", answer.text)
        self.assertIn("changed after the page was shown", answer.text)
        self.assertEqual(before, self.store_bytes())
        # Offered again, with what is stored now.
        _page, found = await self.show(client, child_id)
        answer = await self.send(client, child_id, found[ACTION])
        self.assertEqual(200, answer.status_code)
        self.assert_released(child_id)

    async def test_what_the_page_says_for_each_answer(self):
        child_id = await self.held()
        client = self.panel()
        for status, proof, code, says in (
            ("released", "verified", 200, "The lock is released."),
            ("gone_unconfirmed", "unconfirmed_24h", 200,
             "could not confirm that this is saved"),
            ("not_released", "verified", 409, "It still protects its target."),
            ("result_not_known", "verified", 409,
             "could not find out whether the lock was released"),
        ):
            with self.subTest(status=status):
                _page, found = await self.show(client, child_id)
                with patch.object(
                    self.f3, "release_hold_without_plan", return_value={
                        "status": status, "reason": None, "proof": proof,
                        "child_id": child_id},
                ):
                    answer = await self.send(client, child_id, found[ACTION])
                self.assertEqual(code, answer.status_code)
                self.assertIn(says, answer.text)
                self.assertEqual(
                    status == "gone_unconfirmed", STILL_UNKNOWN in answer.text)
                self.assertEqual(code == 200, ASKED_NOTHING in answer.text)

    async def test_a_release_that_is_not_confirmed_is_not_called_released(self):
        """The real answer, and every page of the step after it."""

        cleanup = runtime_module.TERMINAL_PARENT_CLEANUP_PENDING
        for old in ("transition_processed", cleanup):
            with self.subTest(old=old):
                await self.asyncTearDown()
                await self.asyncSetUp()
                child_id = await self.held()
                self.f3.children.update_runtime(
                    child_id, changes={"reconciliation_result": old})
                client = self.panel()
                _page, found = await self.show(client, child_id)

                def fails(stage):
                    if stage == "after_state_replace":
                        raise LockStorageError("synthetic")

                with patch.object(self.f3.locks, "_fault_hook", fails):
                    answer = await self.send(client, child_id, found[ACTION])
                self.assertEqual(200, answer.status_code)
                self.assertIn("<h1>Lock release not confirmed</h1>", answer.text)
                self.assertIn("could not confirm that this is saved", answer.text)
                shown = [answer.text, (await client.get("/f3")).text]
                after = await client.get(f"/f3/{child_id}")
                # Only a cleanup that is still to end keeps the step listed.
                self.assertEqual(
                    200 if old == cleanup else 404, after.status_code)
                self.assertEqual(old == cleanup, child_id in shown[1])
                shown.append(after.text)
                self.assertNotIn(ACTION, forms(after.text))
                for page in shown:
                    self.assertNotIn("Lock released", page)
                    self.assertNotIn("The lock is released", page)
                    self.assertNotIn("hold_release_finalized", page)
                await self.recover()
                self.assertIn(
                    "No unresolved F3 executions or holds.",
                    (await client.get("/f3")).text)
                self.assert_released(child_id)

    async def test_the_old_actions_still_work_the_old_way(self):
        child_id = await self.held()
        client = self.panel()
        _page, found = await self.show(client, child_id)
        old = set(found) - {ACTION}
        self.assertTrue(old)
        for action in sorted(old):
            with self.subTest(action=action), patch.object(
                self.f3, "release_hold_without_plan", side_effect=AssertionError
            ):
                _page, found = await self.show(client, child_id)
                answer = await self.send(client, child_id, found[action])
                self.assertEqual(409, answer.status_code)
                self.assert_held(child_id)

    async def test_the_list_says_when_there_are_more(self):
        child_id = await self.held()
        client = self.panel()
        self.assertNotIn("There are more.", (await client.get("/f3")).text)
        item = self.f3.reconciliation_item(child_id)
        with patch.object(
            self.f3, "reconciliation_page",
            return_value={"items": [item], "more": True},
        ):
            self.assertIn(
                "Only the first 1 records are shown. There are more.",
                (await client.get("/f3")).text)

    async def test_a_step_record_that_cannot_be_read(self):
        child_id = await self.held()
        client = self.panel()
        with patch.object(
            self.f3.children, "declaration",
            side_effect=runtime_module.ExecutionRecordCorrupt("synthetic"),
        ):
            page, found = await self.show(client, child_id)
        self.assertIn("could not be read", page)
        self.assertNotIn("synthetic", page)
        self.assertEqual({}, found)

    async def test_a_plan_file_that_cannot_be_looked_at(self):
        """The page of the step still answers; it only offers no release."""

        child_id = await self.with_its_records()
        plan_id = self.f3.children.declaration(child_id)["plan_id"]
        client = self.panel()
        for number in (errno.EIO, errno.EACCES):
            with self.subTest(error=errno.errorcode[number]):
                with out_of_reach(
                    self.plan_path(plan_id), OSError(number, "made up")
                ):
                    page, found = await self.show(client, child_id)
                self.assertIn(
                    html.escape(_HOLD_REFUSALS["records_unreadable"]), page)
                self.assertNotIn("made up", page)
                self.assertNotIn(ACTION, found)
                self.assertTrue(found)

    async def test_an_id_that_is_not_listed(self):
        client = self.panel()
        answer = await client.get("/f3/" + "0" * 64)
        self.assertEqual(404, answer.status_code)

    async def test_every_reason_has_its_words(self):
        """Read from the source: a reason that is added needs a text."""

        import inspect

        names = set()
        for method in (
            runtime_module.F3RuntimeIntegration._checked_hold_without_plan,
            runtime_module.F3RuntimeIntegration._hold_without_plan,
        ):
            names |= set(re.findall(
                r'return "([a-z_]+)"', inspect.getsource(method)))
        names |= set(re.findall(
            r'answer\("refused", "([a-z_]+)"\)', inspect.getsource(
                runtime_module.F3RuntimeIntegration.release_hold_without_plan)))
        self.assertEqual(set(_HOLD_REFUSALS), names)


class SetAsidePageTests(_Panel, release._Reload):
    async def test_a_change_that_is_set_aside(self):
        """Its hold is shown without a form, and no record page says it is gone."""

        await self.make()
        for which, kind in (("plan", "change_plan"), ("task", "execution_task")):
            for damage in sorted(set_aside.DAMAGES):
                with self.subTest(which=which, damage=damage):
                    root = self.damaged_copy(
                        which, damage, change=self.held_as_the_product_does)
                    self.at(self.sent_at + release.timedelta(hours=1))
                    service = self.start(root)
                    self.own_runtime = service.f3_runtime
                    client = self.panel(service)
                    page, found = await self.show(client, self.child_id)
                    self.assertIn("This change is set aside", page)
                    self.assertEqual({}, found)
                    rows = self.own_rows(self.child_id)
                    answer = await self.send(client, self.child_id, {
                        "csrf": "x" * 43, "record_generation": "1",
                        "prepared_hash": "0" * 64, "action": ACTION})
                    self.assertEqual(400, answer.status_code)
                    self.assertEqual(rows, self.own_rows(self.child_id))
                    record = await client.get("/records/{}/{}".format(
                        kind, self.plan_id if which == "plan" else self.task_id))
                    self.assertNotIn(
                        "No governance record of this kind", record.text)
                    self.assertNotEqual(404, record.status_code)


release.without_inherited_tests(SetAsidePageTests)


if __name__ == "__main__":
    unittest.main()
