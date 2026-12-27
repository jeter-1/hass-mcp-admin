"""HAMCP-779 (S1): the approval events of an inspected record are counted by
their stored names, also when a configured secret hides a name.

The view shows a fixed marker in place of a hidden name. The fingerprints and
the older mark in ``tests/fixtures/hamcp779_inspection_views.json`` were made
by the code of release beta.25, see
``tests/generate_hamcp779_inspection_views.py``. Every value is made up; no
live Home Assistant.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from generate_hamcp779_inspection_views import (  # noqa: E402
    ADMIN, EVENT, fingerprints, longer, service_over, stores_of, written,
)
from hamcp779_finder_corpus import KNOWN  # noqa: E402
from hamcp779_stored_support import STORES  # noqa: E402
from tests.test_hamcp253_record_acknowledgement import (  # noqa: E402
    APPROVAL_EVENT, SENSITIVE_VALUES, Hamcp253Case, ManualReviewTaskCase,
)

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.governance import task_models  # noqa: E402

SHA256 = "e42f94f991d4585d047778b3e9217aa94405db8d7339d633d0d405e52e2f514f"
RAW = (ROOT / "tests/fixtures/hamcp779_inspection_views.json").read_bytes()
HIDDEN = "unrecognized_value"
SHOWN = 64
GRANT, REJECTION = "external_approval_granted", "external_approval_rejected"
SUPERSESSION = "change_plan_superseded"
VIEWED = "external_approval_viewed"


def secrets_for(name: str) -> dict[str, str]:
    """A configured value that is the name, and one with a space inside it,
    which only the finder of HAMCP-779 sees in the name."""

    return {"the name itself": name, "with a space": name.replace("_", " _", 1)}


class CountChecks:
    """What a view must say, with a name hidden or not."""

    def hide(self, service, *secrets: str) -> None:
        self.addCleanup(secret_set.reset)
        service.sensitive_values = (*SENSITIVE_VALUES, *secrets)
        secret_set.configure(service.sensitive_values)

    def check(self, view: dict, stored: list[str], hidden: str | None) -> None:
        """``view`` against the stored names, of which one is hidden."""

        names = [HIDDEN if name == hidden else name for name in stored]
        approval = [
            shown for shown, name in zip(names, stored) if APPROVAL_EVENT.search(name)
        ]
        self.assertEqual(view["event_count"], len(stored))
        self.assertEqual([row["event"] for row in view["events"]], names[:SHOWN])
        self.assertEqual(view["events_truncated"], len(stored) > SHOWN)
        self.assertEqual(view["approval_event_count"], len(approval))
        self.assertEqual(view["approval_event_sequence"], approval[:SHOWN])
        self.assertEqual(view["approval_events_truncated"], len(approval) > SHOWN)
        if hidden is not None:
            self.assertIn(hidden, stored)
            self.assertNotIn(hidden, json.dumps(view))

    def mark(self, service, kind: dict, view: dict) -> dict:
        return service.acknowledge_governance_record(
            **kind, action="acknowledge", classification="historical_record",
            reason="Made-up reason", record_fingerprint=view["record_fingerprint"],
            principal=ADMIN,
        )


class PlanCountTests(CountChecks, Hamcp253Case):
    async def plan_with(self, name: str) -> str:
        """A plan whose own life wrote the event."""

        if name == GRANT:
            created, _ = await self.approved_plan()
        elif name == REJECTION:
            created = await self.rejected_plan()
        else:
            created = await self.update_plan()
            # A newer plan for the same automation.
            await self.update_plan()
        return created["plan_id"]

    def stored(self, plan_id: str) -> list[str]:
        return [event.event for event in self.repository.get(plan_id).events]

    async def test_a_hidden_grant_rejection_and_supersession_are_counted(self):
        for name in (GRANT, REJECTION, SUPERSESSION):
            plan_id = await self.plan_with(name)
            stored = self.stored(plan_id)
            self.hide(self.service)
            self.check(self.inspect_record("change_plan", plan_id), stored, None)
            for label, secret in secrets_for(name).items():
                with self.subTest(event=name, configured=label):
                    self.hide(self.service, secret)
                    self.check(self.inspect_record("change_plan", plan_id), stored, name)

    async def test_at_64_and_65_approval_events(self):
        plan_id = (await self.update_plan())["plan_id"]
        there = sum(bool(APPROVAL_EVENT.search(event)) for event in self.stored(plan_id))
        ends = (GRANT, REJECTION, SUPERSESSION)
        self.append_events(plan_id, SHOWN - there - len(ends), VIEWED)
        for name in ends:
            self.append_events(plan_id, 1, name)
        for total in (SHOWN, SHOWN + 1):
            stored = self.stored(plan_id)
            # Of the last names one is hidden, or nearly all the others are.
            for name in (*ends, VIEWED):
                for label, secret in secrets_for(name).items():
                    with self.subTest(event=name, total=total, configured=label):
                        self.hide(self.service, secret)
                        view = self.inspect_record("change_plan", plan_id)
                        self.check(view, stored, name)
                        self.assertEqual(view["approval_event_count"], total)
                        self.assertEqual(len(view["approval_event_sequence"]), SHOWN)
                        self.assertEqual(view["approval_events_truncated"], total > SHOWN)
            self.hide(self.service)
            self.append_events(plan_id, 1, SUPERSESSION)

    async def test_what_is_no_approval_event_is_not_counted(self):
        # Free text is no name of an event, whatever words it has.
        texts = ("external approval granted", "Approval_granted", "approval_" + "a" * 100)
        plan_id = (await self.update_plan())["plan_id"]
        before = self.inspect_record("change_plan", plan_id)
        for text in texts:
            self.append_events(plan_id, 1, text)
        self.append_events(plan_id, 1, "made_up_event")
        for secrets in ((), ("made_up_event",), ("external approval granted",)):
            with self.subTest(configured=secrets):
                self.hide(self.service, *secrets)
                view = self.inspect_record("change_plan", plan_id)
                self.assertEqual(view["event_count"], before["event_count"] + len(texts) + 1)
                shown = [row["event"] for row in view["events"][-4:]]
                self.assertEqual(shown[:3], [HIDDEN] * 3)
                self.assertEqual(
                    shown[3], HIDDEN if "made_up_event" in secrets else "made_up_event")
                for name in ("sequence", "count"):
                    self.assertEqual(
                        view["approval_event_" + name], before["approval_event_" + name])

    async def test_a_mark_goes_stale_once_and_can_be_set_again(self):
        for label, secret in secrets_for(REJECTION).items():
            with self.subTest(configured=label):
                self.hide(self.service)
                plan_id = await self.plan_with(REJECTION)
                stored = self.stored(plan_id)
                kind = {"record_kind": "change_plan", "record_id": plan_id}
                self.mark(self.service, kind, self.inspect_record(**self.short(kind)))
                self.hide(self.service, secret)
                view = self.inspect_record(**self.short(kind))
                self.assertEqual(view["acknowledgement"]["state"], "stale")
                self.check(view, stored, REJECTION)
                self.assertEqual(self.mark(self.service, kind, view)["status"], "acknowledged")
                for _start in range(2):
                    view = self.inspect_record(**self.short(kind))
                    self.assertEqual(view["acknowledgement"]["state"], "acknowledged")
                    self.check(view, stored, REJECTION)
                    self.hide(self.restart(), secret)

    @staticmethod
    def short(kind: dict) -> dict:
        return {"kind": kind["record_kind"], "record_id": kind["record_id"]}


class TaskCountTests(CountChecks, ManualReviewTaskCase):
    """The view of an execution task has the same counts."""

    CONSUMED, REFUSED = "approval_consumed", "task_cancellation_rejected"

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.kind = {"record_kind": "execution_task", "record_id": self.task_id}

    def view(self) -> dict:
        return self.recovered.inspect_governance_record(**self.kind)

    def stored(self) -> list[str]:
        return [
            event.event_type
            for event in self.recovered.task_repository.get(self.task_id).events
        ]

    def append(self, name: str, count: int = 1) -> None:
        """Written by the service. A task that ended takes a refused
        cancellation; any other name is let in for the test."""

        if name not in task_models.TERMINAL_OBSERVATION_EVENTS:
            let_in = patch.object(
                task_models, "TERMINAL_OBSERVATION_EVENTS",
                task_models.TERMINAL_OBSERVATION_EVENTS | {name},
            )
            let_in.start()
            self.addCleanup(let_in.stop)
        task = self.recovered.task_repository.get(self.task_id)
        for _ in range(count):
            self.recovered._record_task_event(task, name)

    async def test_a_hidden_grant_rejection_and_supersession_are_counted(self):
        for name in (self.CONSUMED, self.REFUSED, GRANT, REJECTION, SUPERSESSION):
            if name != self.CONSUMED:
                self.append(name)
            stored = self.stored()
            self.hide(self.recovered)
            self.check(self.view(), stored, None)
            for label, secret in secrets_for(name).items():
                with self.subTest(event=name, configured=label):
                    self.hide(self.recovered, secret)
                    self.check(self.view(), stored, name)

    async def test_at_64_and_65_approval_events(self):
        # One approval event is there from the run itself.
        self.append(self.REFUSED, SHOWN - 1)
        for total in (SHOWN, SHOWN + 1):
            stored = self.stored()
            for name in (self.CONSUMED, self.REFUSED):
                for label, secret in secrets_for(name).items():
                    with self.subTest(event=name, total=total, configured=label):
                        self.hide(self.recovered, secret)
                        view = self.view()
                        self.check(view, stored, name)
                        self.assertEqual(view["approval_event_count"], total)
                        self.assertEqual(view["approval_events_truncated"], total > SHOWN)
            self.hide(self.recovered)
            self.append(self.REFUSED)

    async def test_what_is_no_approval_event_is_not_counted(self):
        self.append("task cancellation rejected")
        self.append("made_up_event")
        for secrets in ((), ("made_up_event",), ("task cancellation rejected",)):
            with self.subTest(configured=secrets):
                self.hide(self.recovered, *secrets)
                view = self.view()
                self.assertEqual(view["approval_event_sequence"], [self.CONSUMED])
                self.assertEqual(view["approval_event_count"], 1)
                self.assertEqual(view["events"][-2]["event"], HIDDEN)

    async def test_a_mark_goes_stale_once_and_can_be_set_again(self):
        self.mark(self.recovered, self.kind, self.view())
        stored = self.stored()
        self.assertEqual(self.view()["acknowledgement"]["state"], "acknowledged")
        for secret in secrets_for(self.CONSUMED).values():
            self.hide(self.recovered, secret)
            view = self.view()
            self.check(view, stored, self.CONSUMED)
            if secret == self.CONSUMED:
                self.assertEqual(view["acknowledgement"]["state"], "stale")
                self.assertEqual(
                    self.mark(self.recovered, self.kind, view)["status"], "acknowledged")
            # The second value hides the same name: the mark stays.
            self.assertEqual(self.view()["acknowledgement"]["state"], "acknowledged")
            self.recovered = self.build(self.recovered_gateway)
            self.hide(self.recovered, secret)
            self.assertEqual(self.view()["acknowledgement"]["state"], "acknowledged")


class ReleaseTests(CountChecks, unittest.TestCase):
    """Against what release beta.25 answered and wrote."""

    def setUp(self) -> None:
        self.assertEqual(hashlib.sha256(RAW).hexdigest(), SHA256)
        self.made = json.loads(RAW)
        self.addCleanup(secret_set.reset)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        secret_set.configure(KNOWN)

    def test_a_record_without_a_hidden_name_keeps_its_fingerprint(self) -> None:
        old, seen = self.made["fingerprints"], 0
        for index, (name, store) in enumerate(stores_of(STORES)):
            with self.subTest(store=name):
                root = written(self.root / str(index) / "plans", store)
                found = fingerprints(root, store["now"], KNOWN)
                self.assertEqual(found, old[name])
                seen += len(found)
        self.assertEqual(seen, sum(map(len, old.values())) - 1)

    def test_nor_does_a_plan_with_more_events_than_are_shown(self) -> None:
        store = STORES["acknowledged"]
        record = store["plans"]["failed"]["plan_id"]
        root = written(self.root / "plans", store)
        self.assertEqual(
            {f"change_plan:{record}": longer(root, store["now"], KNOWN, record)},
            self.made["fingerprints"]["longer"],
        )

    def test_a_mark_the_release_set_while_the_name_was_hidden(self) -> None:
        store = self.made["rejected"]
        root = written(self.root / "plans", store)
        kind = {
            "record_kind": "change_plan", "record_id": store["plans"]["rejected"]["plan_id"],
        }
        known = (*KNOWN, EVENT)
        service = service_over(root, store["now"], known)
        view = service.inspect_governance_record(**kind)
        # The rejection was hidden and not counted; now it is hidden and counted.
        self.assertEqual(view["events"], store["view"]["events"])
        self.assertEqual(store["view"]["approval_event_count"], 2)
        self.check(
            view, [event.event for event in service.repository.get(kind["record_id"]).events],
            EVENT,
        )
        self.assertEqual(view["approval_event_count"], 3)
        self.assertEqual(view["acknowledgement"]["state"], "stale")
        self.assertEqual(self.mark(service, kind, view)["status"], "acknowledged")
        for _start in range(2):
            view = service.inspect_governance_record(**kind)
            self.assertEqual(view["acknowledgement"]["state"], "acknowledged")
            service = service_over(root, store["now"], known)


if __name__ == "__main__":
    unittest.main()
