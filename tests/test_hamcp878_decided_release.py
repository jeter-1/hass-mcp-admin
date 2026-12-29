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
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from tests import test_hamcp777_release_is_stored as stored
from tests import test_hamcp797_release_audit as audit
from tests import test_hamcp878_release_page as pages
from tests.approval_identity_support import admin_verifier

from ha_mcp_engineering.approval_web import create_approval_application
from ha_mcp_engineering.f3_runtime import runtime as runtime_module

ACTION = "release_hold_after_verified_resolution"
DECIDED = "hold_release_decided"
RELEASED = "hold_released_after_verified_resolution"
STORAGE = stored.LockStorageError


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


class DecidedReleasePageTests(_Decided):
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
