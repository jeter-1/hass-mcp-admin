"""HAMCP-953: the step list (manifest) of one change holds that of another.

The stored hash says that the list is whole, not whose steps it names. So a
read of the list also compares the ids: every step must be of the task the
file is named after, and of the plan of that task.

Here T1 is the change whose list is replaced, and T2 the change whose list
is put there. Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import timedelta
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_hamcp777_server_starts as served  # noqa: E402
from tests import test_hamcp937_stop_until_restart as running  # noqa: E402
from tests import test_hamcp953_another_plan_in_the_file as plans  # noqa: E402
from tests.test_dev14_configuration_plans import (  # noqa: E402
    PROPOSED_AUTOMATION,
)
from tests.test_hamcp797_never_sent import CHILDREN, _Stop, stop_at  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime  # noqa: E402
from ha_mcp_engineering.f3_runtime.repository import (  # noqa: E402
    ExecutionRecordCorrupt,
    canonical_hash,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    STORAGE_REFUSAL_NEXT_STEP,
)
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools import governance as governance_tools  # noqa: E402

REFUSED = "F3 manifest identity changed"
STORES = Path(__file__).parent / "fixtures" / "hamcp882_beta25_running_change"


def hashed(manifest):
    """The bytes of this list with a fresh hash, as the server stores one."""

    value = {key: item for key, item in manifest.items()
             if key != "manifest_hash"}
    value["manifest_hash"] = canonical_hash(value)
    return json.dumps(value).encode()


class _TwoChanges(running._RunningServer):
    def path(self, created):
        return (self.root / "plans" / "f3-child-execution-v1"
                / f"{self.task_id(created)}.manifest.json")

    def task_id(self, created):
        return self.task(created).task_id

    def stored(self):
        return plans.everything(self.root / "plans")

    async def stopped(self, created, *, name="commit_dispatch_intent", step=1):
        """The process stops in this call for step ``step``, with its claim."""

        with patch.object(
            CHILDREN, name, stop_at(getattr(CHILDREN, name), step)
        ), self.assertRaises(_Stop):
            await self.apply(created)

    async def sent_and_unsent(self):
        """T1 was sent and its task does not say so; T2 was not sent."""

        self.second = await self.approved("synthetic_two")
        await self.stopped(self.second)
        self.first = await self.change("synthetic_one")
        await self.killed(self.first, after="send")

    async def both_sent(self):
        self.second = await self.change("synthetic_two")
        await self.cut_off_after_the_send(self.second)
        self.first = await self.change("synthetic_one")
        await self.killed(self.first, after="send")

    def swap(self):
        """T2's whole list into T1's file. Returns T1's own list."""

        path = self.path(self.first)
        own = path.read_bytes()
        path.write_bytes(self.path(self.second).read_bytes())
        return own

    async def again(self):
        await self.asyncTearDown()
        await self.asyncSetUp()

    def ready(self):
        return self.runtime.readiness_state()["execution_ready"]


class ReadTests(_TwoChanges):
    """What the read of one list refuses. Every hash is fresh and right."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.first = await self.create_hvac_plan()
        await self.approve(self.first)
        await self.stopped(self.first)
        self.children = self.runtime.children
        self.asked = self.task_id(self.first)
        self.file_of_first = self.path(self.first)
        self.good = json.loads(self.file_of_first.read_bytes())
        self.assertEqual(3, len(self.good["declarations"]))

    def assert_refused(self, value):
        self.file_of_first.write_bytes(hashed(value))
        before = self.stored()
        for read in (
            lambda: self.children.manifest_for_task(self.asked),
            lambda: self.children.manifest_for_task(self.asked, locked=True),
            lambda: self.children.declarations_for_task(self.asked),
            self.children.all_declarations,
        ):
            with self.assertRaisesRegex(ExecutionRecordCorrupt, REFUSED):
                read()
        self.assertEqual(before, self.stored())

    def changed(self, change):
        value = copy.deepcopy(self.good)
        change(value)
        return value

    async def test_its_own_list_is_read(self):
        self.file_of_first.write_bytes(hashed(self.good))
        self.assertEqual(self.good, self.children.manifest_for_task(self.asked))
        self.assertEqual(
            tuple(self.good["declarations"]),
            self.children.declarations_for_task(self.asked))

    async def test_a_missing_list_is_no_damaged_list(self):
        self.file_of_first.unlink()
        self.assertIsNone(self.children.manifest_for_task(self.asked))
        self.assertEqual((), self.children.declarations_for_task(self.asked))

    async def test_only_the_task_is_another(self):
        self.assert_refused(self.changed(
            lambda value: value["public_task"].update(task_id="a" * 32)))

    async def test_one_step_is_of_another_task_or_plan(self):
        for field in ("public_task_id", "plan_id"):
            for place in range(3):
                with self.subTest(field=field, place=place):
                    self.assert_refused(self.changed(
                        lambda value: value["declarations"][place].update(
                            {field: "a" * 32})))

    async def test_a_field_is_missing_or_has_another_shape(self):
        def without(*place):
            def change(value):
                for key in place[:-1]:
                    value = value[key]
                del value[place[-1]]
            return change

        def put(item, *place):
            def change(value):
                for key in place[:-1]:
                    value = value[key]
                value[place[-1]] = item
            return change

        for name, change in {
            "no task": without("public_task"),
            "no task id": without("public_task", "task_id"),
            "no plan id of the task": without("public_task", "plan_id"),
            "no steps": without("declarations"),
            "no task id of a step": without(
                "declarations", 1, "public_task_id"),
            "no plan id of a step": without("declarations", 1, "plan_id"),
            **{f"the task is {item!r}": put(item, "public_task")
               for item in (None, 1, "text", [])},
            **{f"the steps are {item!r}": put(item, "declarations")
               for item in (None, 1, "", "text", {})},
            **{f"a step is {item!r}": put(item, "declarations", 1)
               for item in (None, 1, "text", [])},
        }.items():
            with self.subTest(name=name):
                self.assert_refused(self.changed(change))


class PublicationTests(_TwoChanges):
    """T1's own task and plan learn from the list what was sent."""

    def publish(self):
        return self.runtime._publish_task_intents(
            self.task_id(self.first), skip_locked=False)

    async def test_the_list_of_another_change(self):
        for make in (self.both_sent, self.sent_and_unsent):
            with self.subTest(make=make.__name__):
                await self.again()
                await make()
                own = self.swap()
                before = self.stored()
                with self.assertRaisesRegex(ExecutionRecordCorrupt, REFUSED):
                    self.publish()
                self.assertEqual(before, self.stored())
                # With its own list the same call makes the send public.
                self.path(self.first).write_bytes(own)
                self.assert_published()

    def assert_published(self):
        child = self.child(self.first).execution_identity().task_id
        self.assertEqual([], self.task(self.first).provider_attempts)
        self.assertTrue(self.publish())
        self.assertEqual([child], [
            item["child_execution_id"]
            for item in self.task(self.first).provider_attempts])
        self.assertEqual(
            "verification_required", self.plan(self.first).status.value)

    async def test_the_file_changes_between_the_two_reads(self):
        await self.both_sent()
        own, before, reads = None, {}, []
        real = self.runtime._intents_to_publish

        def read(task_id):
            nonlocal own
            found = real(task_id)
            reads.append(task_id)
            if len(reads) == 1:
                self.assertEqual(1, len(found[0]))
                own = self.swap()
                before.update(self.stored())
            return found

        with patch.object(self.runtime, "_intents_to_publish", read):
            with self.assertRaisesRegex(ExecutionRecordCorrupt, REFUSED):
                self.publish()
        self.assertEqual(1, len(reads))
        self.assertEqual(before, self.stored())
        self.path(self.first).write_bytes(own)
        self.assert_published()


class CancelTests(_TwoChanges):
    async def refused(self):
        with self.assertRaises(Exception) as caught:
            await self.service.cancel_execution_task(self.task_id(self.first))
        return caught.exception

    async def test_a_sent_change_is_not_reported_as_unsent(self):
        await self.sent_and_unsent()
        own, sent = self.swap(), self.sent()
        before = self.stored()
        self.assertIsInstance(await self.refused(), ExecutionRecordCorrupt)
        self.assertEqual(before, self.stored())

        # The tool: the client is not told that nothing was sent.
        with patch.object(
            governance_tools.GOVERNANCE, "service", self.service
        ):
            text = await governance_tools.cancel_execution_task(
                self.task_id(self.first))
        reply = json.loads(text)
        self.assertIs(False, reply["success"])
        self.assertEqual("ExecutionRecordCorrupt", reply["error"])
        for word in ("cancelled", "dispatch", "not sent"):
            self.assertNotIn(word, text)
        self.assertEqual(before, self.stored())

        # Its own list back and one restart: both end as they should.
        self.path(self.first).write_bytes(own)
        self.start_again()
        await self.look("startup", timedelta(seconds=1))
        for _ in range(8):
            await self.look()
        self.assertTrue(self.ready())
        self.assertEqual(
            "succeeded_verified", self.task(self.first).state.value)
        # T2 had its claim and its approval, so it is sent now, and once.
        self.assertEqual(
            "succeeded_verified", self.task(self.second).state.value)
        self.assertEqual([*sent, ("automation", "synthetic_two")], self.sent())

    async def test_with_its_own_list(self):
        await self.sent_and_unsent()
        refused = await self.refused()
        self.assertIsInstance(refused, GovernanceError)
        self.assertEqual(
            ErrorCode.CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH, refused.code)
        reply = await self.service.cancel_execution_task(
            self.task_id(self.second))
        self.assertEqual("cancelled_pre_dispatch", reply["status"])
        self.assertIs(False, reply["provider_dispatch_occurred"])
        self.assertTrue(self.child(self.second).terminal)


class PassTests(_TwoChanges):
    async def test_the_change_waits_and_nothing_is_written(self):
        for make in (self.both_sent, self.sent_and_unsent):
            with self.subTest(make=make.__name__):
                await self.again()
                await make()

                async def sweep():
                    return await self.service.reconcile_execution_tasks(
                        trigger="periodic")

                # T1 waits for the pass that makes its send public.
                own = await sweep()
                self.assertEqual((2, 0, 0), tuple(own[key] for key in (
                    "checked", "completed", "manual_review_required")))
                self.swap()
                before, sent = self.stored(), self.sent()
                for _ in range(2):
                    self.assertEqual(own, await sweep())
                    await self.look()
                    self.assertFalse(self.ready())
                    self.assertIn(
                        "recovery_pass",
                        self.runtime.readiness_state()["faults"])
                self.assertEqual(before, self.stored())
                self.assertEqual(sent, self.sent())

    async def test_an_unsent_step_after_a_sent_one_is_not_ended(self):
        """H4: step 1 was sent, step 2 was not and its claim is live."""

        for swapped in (True, False):
            with self.subTest(swapped=swapped):
                await self.again()
                self.second = await self.approved("synthetic_two")
                await self.stopped(self.second)
                self.first = await self.create_hvac_plan()
                await self.approve(self.first)
                await self.stopped(self.first, step=2)
                task_id = self.task_id(self.first)
                step = self.runtime.children.declarations_for_task(task_id)[1]
                child = self.runtime.children.get(step["child_id"])
                self.assertIsNone(child.dispatch_intent)
                self.assertFalse(child.terminal)
                if swapped:
                    self.swap()
                before = self.stored()

                def end():
                    return self.runtime._reconcile_orphaned_child(
                        step, now=self.clock[0])

                if swapped:
                    with self.assertRaisesRegex(
                        ExecutionRecordCorrupt, REFUSED
                    ):
                        end()
                else:
                    self.assertEqual((False, False), end())
                self.assertEqual(before, self.stored())
                self.assertEqual(
                    child, self.runtime.children.get(step["child_id"]))

    async def test_an_expired_step_without_a_claim(self):
        for swapped in (True, False):
            with self.subTest(swapped=swapped):
                await self.again()
                self.second = await self.approved("synthetic_two")
                await self.stopped(self.second)
                self.first = await self.approved("synthetic_one")
                await self.stopped(self.first, name="claim")
                task_id = self.task_id(self.first)
                (step,) = self.runtime.children.declarations_for_task(task_id)
                self.assertIsNone(self.runtime.children.get(step["child_id"]))
                self.clock[0] = (
                    f3_runtime._dispatch_authority_expiry(
                        self.service._load(self.first["plan_id"]))
                    + plans.RETRY_WINDOW + timedelta(seconds=1))
                if swapped:
                    self.swap()
                before = self.stored()

                def end():
                    return self.runtime._terminate_expired_unclaimed(
                        step, now=self.clock[0])

                if swapped:
                    with self.assertRaisesRegex(
                        ExecutionRecordCorrupt, REFUSED
                    ):
                        end()
                    self.assertEqual(before, self.stored())
                else:
                    self.assertTrue(end())
                    self.assertTrue(self.runtime.children.get(
                        step["child_id"]).terminal)

    async def test_the_file_changes_while_the_steps_run(self):
        """After step 1 was sent, T1's file holds T2's list. No other step is
        sent. That was so before this check too, by another refusal."""

        self.second = await self.approved("synthetic_two")
        await self.stopped(self.second)
        self.first = await self.create_hvac_plan()
        await self.approve(self.first)
        real, own, sent = CHILDREN.record_dispatch_result, [], self.sent()

        def record(children, *args, **options):
            result = real(children, *args, **options)
            if not own:
                own.append(self.swap())
            return result

        with patch.object(CHILDREN, "record_dispatch_result", record):
            with self.assertRaisesRegex(ExecutionRecordCorrupt, REFUSED):
                await self.apply(self.first)
        self.assertEqual([self.HELPER], self.sent()[len(sent):])


class RollbackTests(_TwoChanges):
    async def test_the_steps_of_another_change_prove_nothing(self):
        """H5: both changed one automation, T1 first, T2 after it.

        T1 cannot be undone on its own: the automation no longer is what T1
        left. By T2's list it would be, because both name their step alike.
        """

        self.first = await self.create_automation_plan()
        await self.approve(self.first)
        await self.apply(self.first)
        config = copy.deepcopy(PROPOSED_AUTOMATION)
        config["alias"] = "Synthetic later name"
        self.second = await self.service.create_configuration_plan(
            title="Synthetic later change",
            description="Synthetic damage fixture",
            operations=[{
                "operation_id": "update_comfort_automation",
                "resource_type": "automation",
                "action": "update",
                "target_id": "apply_hvac_comfort",
                "depends_on": [],
                "proposed_config": config,
            }],
        )
        await self.approve(self.second)
        await self.apply(self.second)
        for created in (self.first, self.second):
            self.assertEqual(
                "succeeded_verified", self.task(created).state.value)

        async def undo(created):
            return await self.service.rollback_change(
                created["plan_id"], created["plan_hash"])

        with self.assertRaises(GovernanceError) as refused:
            await undo(self.first)
        self.assertEqual(
            ErrorCode.ROLLBACK_NOT_AVAILABLE, refused.exception.code)

        own = self.swap()
        before, sent = self.stored(), self.sent()
        with self.assertRaisesRegex(ExecutionRecordCorrupt, REFUSED):
            await undo(self.first)
        self.assertEqual(before, self.stored())
        self.assertEqual(sent, self.sent())

        self.path(self.first).write_bytes(own)
        self.assertEqual(
            "rollback_plan_created", (await undo(self.second))["status"])


ANSWER = {
    "entity_id": "sensor.sample", "state": "21",
    "attributes": {"friendly_name": "Sample"},
    "last_changed": "2026-01-01T00:00:00+00:00",
    "last_updated": "2026-01-01T00:00:00+00:00",
}


class RealStartTests(plans.RealStartTests):
    """The real server; one change was sent, the other one has ended."""

    test_the_change_is_set_aside = None
    test_its_locks_are_not_proven = None
    test_the_file_changes_between_the_survey_and_the_first_pass = None

    def list_of(self, change):
        return served.starts._one(
            self.root, f"{getattr(self, change + '_task')}.manifest.json")

    def stored(self):
        return {name: data for name, data in plans.everything(self.root).items()
                if not name.endswith(".lock")}

    def lists(self):
        found = {path.name: path.read_bytes()
                 for path in self.root.rglob("*.manifest.json")}
        self.assertTrue(found)
        return found

    def configured(self, **changes):
        """The tools read the settings once, when their module is loaded. In
        the add-on both are the same settings."""

        settings = super().configured(**changes)
        reads = patch.object(compatibility.REST_CLIENT, "settings", settings)
        reads.start()
        self.addCleanup(reads.stop)
        return settings

    def answering(self):
        """Home Assistant answers the read of one state, and nothing else."""

        start = asyncio.start_server

        async def start_server(handler, host=None, port=None, **options):
            if port != self.ha_port:
                return await start(handler, host, port, **options)

            async def home_assistant(reader, writer):
                head = await reader.readuntil(b"\r\n\r\n")
                line = head.split(b"\r\n")[0].decode("latin1")
                self.ha_requests.append(line)
                body, status = b"", b"503 x"
                if line.startswith("GET /api/states/sensor.sample "):
                    body, status = json.dumps(ANSWER).encode(), b"200 OK"
                writer.write(
                    b"HTTP/1.1 " + status
                    + b"\r\nContent-Type: application/json"
                    + b"\r\nContent-Length: " + str(len(body)).encode()
                    + b"\r\nConnection: close\r\n\r\n" + body)
                await writer.drain()
                writer.close()

            return await start(home_assistant, host, port, **options)

        return patch.object(asyncio, "start_server", start_server)

    async def restricted_probe(self):
        error = await self.off_probe()
        health = await self.health()
        read = await self.tool("get_entity", {"entity_id": "sensor.sample"})
        listed = await self.tool("list_change_plans", {})
        name, arguments = served.starts.direct_writes()[0]
        control = await self.tool(name, arguments)
        return error, health, read, listed, control

    def assert_restricted(self, answers):
        error, health, read, listed, control = answers
        self.assertEqual("execution_task_storage_error", error)
        self.assertEqual("unavailable", health["governance"]["status"])
        # The file is not named (known, HAMCP-953).
        self.assertEqual({
            "error_code": "execution_task_storage_error",
            "records": [], "records_truncated": False,
            "next_step": STORAGE_REFUSAL_NEXT_STEP,
        }, health["governance"]["f3"]["readiness"]["governance_storage"])
        self.assertTrue(read["success"], (read, self.ha_requests))
        self.assertEqual("21", read["data"]["state"])
        self.assertIn(
            "GET /api/states/sensor.sample HTTP/1.1", self.ha_requests)
        for refused in (listed, control):
            self.assertIs(False, refused["success"])
            self.assertEqual(
                "execution_task_storage_error", refused["error_code"])

    async def test_the_list_of_another_change(self):
        for change, other in (("sent", "finished"), ("finished", "sent")):
            with self.subTest(change=change):
                self.restore()
                path, locks = self.list_of(change), self.lock_rows()
                own = path.read_bytes()
                path.write_bytes(self.list_of(other).read_bytes())
                stored = self.stored()
                for start in range(served.STARTS):
                    with self.subTest(start=start + 1), self.answering():
                        self.assert_restricted(
                            await self.served(self.restricted_probe))
                        self.assertEqual(stored, self.stored())
                        self.assertEqual(locks, self.lock_rows())
                        self.assertEqual([], [
                            item for item in self.ha_requests
                            if not item.startswith("GET ")])
                # Its own list back and one start.
                path.write_bytes(own)
                self.assertEqual("pending", await self.served(self.open_probe))
                self.assertEqual([], self.summary.get("damaged_records", []))

    async def test_a_store_of_beta_25_opens(self):
        stores = sorted(STORES.glob("*/plans"))
        self.assertTrue(stores)
        for store in stores:
            with self.subTest(store=store.parent.name):
                shutil.rmtree(self.root)
                shutil.copytree(store, self.root)
                lists = self.lists()
                self.assertEqual("drained", await self.served(self.open_probe))
                self.assertEqual(lists, self.lists())


class InterruptedStartTests(served.FinishedJournalTests):
    """The process ended after the journal, before the list was stored."""

    test_a_change_that_was_never_sent = None
    test_a_change_that_was_sent = test_a_change_that_ended = None

    async def test_the_journal_gives_the_list(self):
        await self.finished_journal("never sent")
        path = served.starts._one(self.root, f"{self.task_id}.manifest.json")
        own = json.loads(path.read_bytes())
        path.unlink()

        async def probe():
            status, body = await self.ready()
            self.assertEqual((200, "ready"), (status, body["status"]))
            self.assertIs(True, body["f3_execution_ready"])

        await self.start(probe)
        self.assertEqual([], self.journals())
        self.assertEqual(own, json.loads(path.read_bytes()))


def tearDownModule():
    served.starts.tearDownModule()


if __name__ == "__main__":
    unittest.main()
