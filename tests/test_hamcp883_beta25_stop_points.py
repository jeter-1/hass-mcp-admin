"""HAMCP-883, HAMCP-911: beta.25 stopped right after one of its file writes.

The stores under ``tests/fixtures/hamcp883_beta25_stop_points`` were written
only by v2.4.2-beta.25 (see the provenance file). It left the mark of its start
also on steps that it sent and verified afterwards, and it stores a sent step
as failed while that step is still checked. Neither says that anything failed.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.f3_runtime import runtime as runtime_module  # noqa: E402
from ha_mcp_engineering.governance.models import (  # noqa: E402
    PlanStatus,
    StepExecutionStatus,
)
# The modules, not the classes, so their own tests are not collected here.
from tests import test_hamcp883_corrected_plan as corrected  # noqa: E402
from tests import test_hamcp911_interrupted_step as interrupted  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/hamcp883_beta25_stop_points"
PROVENANCE = ROOT / "tests/fixtures/hamcp883_beta25_stop_points_provenance.json"
GENERATOR = ROOT / "scripts/generate_hamcp883_beta25_stop_points_fixture.py"
MINUTE = timedelta(minutes=1)
AS_IT_RUNS = interrupted.ORDERS[0]
MARK = {"write_attempted": False, "reason": "server_restart_after_incomplete_apply"}
VERIFIED, FAILED = "applied_verified", "failed"
NOT_ATTEMPTED = "not_attempted_dependency_failure"
RUNNING = "first_step_verified"
ENDED = {
    "task_ended": [VERIFIED, VERIFIED, NOT_ATTEMPTED],
    "task_ended_after_outage": [VERIFIED, VERIFIED, FAILED],
}
STEPS = {RUNNING: [VERIFIED, NOT_ATTEMPTED, NOT_ATTEMPTED], **ENDED}
OTHER_RECEIPT = {"write_attempted": True, "reason": "synthetic"}


def _provenance() -> dict:
    return json.loads(PROVENANCE.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FixtureProvenanceTests(unittest.TestCase):
    def test_fixture_bytes_match_the_shipped_writer(self):
        data = _provenance()
        self.assertEqual("v2.4.2-beta.25", data["source"]["tag"])
        self.assertEqual(
            "5cbc80f9f23b69f0ef5c030bad16e6878cf4088c", data["source"]["commit"]
        )
        self.assertEqual(data["generator_sha256"], _sha256(GENERATOR))
        self.assertEqual(sorted(STEPS), sorted(data["records"]))
        for kind, record in data["records"].items():
            with self.subTest(kind=kind):
                on_disk = {
                    str(path.relative_to(FIXTURES / kind)): _sha256(path)
                    for path in sorted((FIXTURES / kind).rglob("*"))
                    if path.is_file()
                }
                self.assertEqual(record["files"], on_disk)
                self.assertEqual(STEPS[kind], record["steps"])
                self.assertEqual([MARK] * 3, record["step_receipts"])
                self.assertEqual([False] * 3, record["step_has_text"])


class _Updated(interrupted._Interrupted):
    async def uninterrupted(self):
        """What the same change ends as when nothing stops it."""

        self.created = await self.create_hvac_plan()
        await self.approve(self.created)
        await self.service.apply(self.created["plan_id"], self.created["plan_hash"])
        return corrected.result_of(self.plan(self.created).to_dict())

    async def updated(self, kind):
        """The files of beta.25, in a house where its steps were sent."""

        await self.fresh()
        facts = _provenance()["records"][kind]
        # The same steps go out here, so that the made-up house has them.
        same = self.created = await self.create_hvac_plan()
        await self.killed(same, after="send", step=facts["sent_steps"] - 1)
        for path in list(self.root.iterdir()):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.copytree(FIXTURES / kind / "plans", self.root / "plans")
        shutil.copyfile(FIXTURES / kind / "audit.jsonl", self.audit_path)
        self.created = {"plan_id": facts["plan_id"], "plan_hash": facts["plan_hash"]}
        self.clock[0] = datetime.fromisoformat(facts["last_write_at"]) + MINUTE
        self.start_again()
        plan, task = self.plan(self.created), self.task(self.created)
        self.assertEqual(facts["plan_status"], plan.status.value)
        self.assertEqual(facts["plan_outcome"], plan.execution_outcome)
        self.assertEqual(facts["plan_failure_information"], plan.failure_information)
        self.assertEqual(facts["task_state"], task.state.value)
        self.assertEqual(
            STEPS[kind], [each.execution_status.value for each in plan.operations]
        )
        self.assertEqual(
            [MARK] * 3, [each.execution_receipt for each in plan.operations]
        )
        self.assertEqual(facts["sent_steps"], len(self.sent()))
        return self.created

    def assert_no_mark(self, created):
        for operation in self.plan(created).operations:
            self.assertNotEqual(MARK, operation.execution_receipt)

    def events(self):
        return corrected.corrections(self.audit_path)


class RunningChangeTests(_Updated):
    async def test_the_remaining_steps_go_out_once(self):
        """In the order of the application: the F3 recovery goes first."""

        expected = await self.uninterrupted()
        created = await self.updated(RUNNING)
        await self.passes(AS_IT_RUNS, MINUTE, MINUTE)
        self.assert_complete(created)
        # No step says any more that it was not attempted.
        self.assert_no_mark(created)
        self.assertEqual(expected, corrected.result_of(self.plan(created).to_dict()))

    async def test_the_older_reconciler_alone_ends_it(self):
        """As with beta.25: it ends the task, and no further step goes out."""

        created = await self.updated(RUNNING)
        await self.service.reconcile_execution_tasks(trigger="startup")
        self.assertEqual("failed_post_dispatch", self.task(created).state.value)
        await self.passes(AS_IT_RUNS, MINUTE, MINUTE)
        self.assertEqual(1, len(self.sent()))
        self.assertEqual("failed_post_dispatch", self.task(created).state.value)
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assert_nothing_left()

    async def test_nothing_goes_out_after_the_approval(self):
        created = await self.updated(RUNNING)
        self.clock[0] = datetime.fromisoformat(
            _provenance()["records"][RUNNING]["approval_expires_at"]
        )
        await self.passes(AS_IT_RUNS, MINUTE)
        self.assertEqual(1, len(self.sent()))
        self.assertNotEqual(PlanStatus.APPLIED, self.plan(created).status)
        self.assertNotEqual("succeeded_verified", self.task(created).state.value)
        self.assert_nothing_left()

    async def test_nothing_goes_out_when_the_plan_says_more(self):
        """The files of beta.25 with one thing changed that no start writes."""

        for name, change in SAYS_MORE.items():
            with self.subTest(name=name):
                created = await self.updated(RUNNING)
                plan = self.plan(created)
                change(plan)
                self.repository.save(plan)
                await self.passes(AS_IT_RUNS, MINUTE, MINUTE, 4)
                self.assertEqual(1, len(self.sent()))
                self.assertNotEqual(PlanStatus.APPLIED, self.plan(created).status)


class TakenBackTests(_Updated):
    async def test_only_the_marks_go(self):
        """A step that was sent keeps its state; only one that was not waits."""

        waits = {NOT_ATTEMPTED: "pending"}
        for kind, steps in STEPS.items():
            with self.subTest(kind=kind):
                plan = self.plan(await self.updated(kind))
                self.assertTrue(runtime_module._undo_restart_failure(plan))
                self.assertEqual(
                    [(waits.get(step, step), None) for step in steps],
                    [
                        (each.execution_status.value, each.execution_receipt)
                        for each in plan.operations
                    ],
                )
                self.assertIsNone(plan.failure_information)


class EndedChangeTests(_Updated):
    async def corrects(self, status):
        created, calls = self.created, len(self.gateway.calls)
        await self.runtime.recover_once("startup")
        self.assertEqual([(status, "applied")], self.events())
        # No provider is read, and nothing is sent.
        self.assertEqual(calls, len(self.gateway.calls))
        self.assert_no_mark(created)
        self.assert_nothing_left()
        return corrected.result_of(self.plan(created).to_dict())

    async def test_the_start_says_that_it_was_applied(self):
        expected = await self.uninterrupted()
        for kind in ENDED:
            with self.subTest(kind=kind):
                await self.updated(kind)
                self.assertEqual(
                    expected, await self.corrects("verification_required")
                )

    async def test_also_when_a_read_marked_it_as_expired(self):
        expected = await self.uninterrupted()
        for kind in ENDED:
            with self.subTest(kind=kind):
                created = await self.updated(kind)
                self.clock[0] += timedelta(hours=30)
                self.service.get_plan(created["plan_id"])
                self.assertEqual(PlanStatus.EXPIRED, self.plan(created).status)
                self.start_again()
                self.assertEqual(expected, await self.corrects("expired"))

    async def test_a_plan_that_says_more_stays(self):
        """The files of beta.25 with one thing changed that no start writes."""

        for kind in ENDED:
            for name, change in SAYS_MORE.items():
                with self.subTest(kind=kind, name=name):
                    created = await self.updated(kind)
                    plan = self.plan(created)
                    self.assertTrue(
                        runtime_module._undo_restart_failure(self.plan(created))
                    )
                    change(plan)
                    before = plan.to_dict()
                    self.assertFalse(runtime_module._undo_restart_failure(plan))
                    self.assertEqual(before, plan.to_dict())
                    self.repository.save(plan)
                    await self.runtime.recover_once("startup")
                    self.assertEqual(before, self.plan(created).to_dict())
                    self.assertEqual([], self.events())


def _step(number, **values):
    def change(plan):
        for name, value in values.items():
            setattr(plan.operations[number], name, value)

    return change


# Product code writes none of these: each is one field away from a real store.
SAYS_MORE = {
    "a verified step with another receipt": _step(
        0, execution_receipt=dict(OTHER_RECEIPT)
    ),
    "a verified step with one more detail": _step(
        0, execution_receipt={**MARK, "detail": "x"}
    ),
    "a verified step with a text": _step(
        0, failure_information=dict(corrected.OTHER)
    ),
    "the last step with another receipt": _step(
        2, execution_receipt=dict(OTHER_RECEIPT)
    ),
    "the last step with a text": _step(2, failure_information=dict(corrected.OTHER)),
    "a step that was not attempted, without the mark": _step(
        2, execution_status=StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE,
        execution_receipt=None,
    ),
    "a waiting step with the mark of the start": _step(
        2, execution_status=StepExecutionStatus.PENDING
    ),
    "a step whose check failed": _step(
        2, execution_status=StepExecutionStatus.VERIFICATION_FAILED,
        execution_receipt=None,
    ),
}


if __name__ == "__main__":
    unittest.main()
