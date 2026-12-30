"""HAMCP-881, HAMCP-886: which tasks the older reconciler ends, state by state.

Every plan status, open task state, owner, dispatch and deadline is put through
``reconcile_execution_tasks`` with stub records. Only what it decides is
recorded: which of its three ending calls it makes, and how it counts the task.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import itertools
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta")
)

from ha_mcp_engineering.f3_runtime.runtime import F3_EXECUTION_AUTHORITY
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.task_models import (
    ExecutionTaskState,
    TERMINAL_TASK_STATES,
)

ENDED = (PlanStatus.APPLIED, PlanStatus.FAILED, PlanStatus.VERIFICATION_FAILED)
OPEN_STATES = tuple(s for s in ExecutionTaskState if s not in TERMINAL_TASK_STATES)
# "intent": F3 finds a stored intent. Only an F3 task can have one.
FLAGS = ("f3", "intent", "dispatched", "expired", "approved", "lifecycle", "restart")
COUNTS = ("completed", "pending", "manual_review_required", "failed")


def decide(status, state, *, runtime=True, **flags):
    """The calls made for one open task, and the one count that went up."""

    calls = []
    task = SimpleNamespace(
        task_id="task",
        plan_id="plan",
        plan_hash="hash",
        operation="operation",
        target="target",
        state=state,
        legacy_projection=(
            {"execution_authority": F3_EXECUTION_AUTHORITY} if flags["f3"] else {}
        ),
    )
    plan = SimpleNamespace(
        status=status,
        operation=SimpleNamespace(value="operation"),
        contract_version=2,
    )

    def call(name):
        return lambda *_args, **_kwargs: calls.append(name)

    metrics = SimpleNamespace(navigation_metrics=lambda: {})
    service = SimpleNamespace(
        repository=metrics,
        task_repository=SimpleNamespace(
            navigation_metrics=lambda: {}, list_nonterminal=lambda: [task]
        ),
        f3_runtime=object() if runtime else None,
        _task_reconciliation_runs=0,
        _plan_locks={},
        _load_task=lambda _id: task,
        _load=lambda _id: plan,
        plan_hash=lambda _plan: "hash",
        _task_target=lambda _plan: "target",
        _task_is_dispatched=lambda _task: flags["dispatched"],
        _f3_owns_post_dispatch_reconciliation=lambda _task: flags["intent"],
        # As in the service: a task that was not dispatched has no deadline.
        _task_deadline_expired=lambda _task: flags["dispatched"] and flags["expired"],
        _valid_external_approval=lambda *_args: flags["approved"],
        _eligible_lifecycle_reconciliation=lambda _plan: flags["lifecycle"],
        _restart_reconciliation_candidate=lambda _plan: flags["restart"],
        _project_task_after_apply=call("project"),
        _manual_review_task=call("manual_review"),
        _terminalize_restart_reconciliation=call("restart_deadline"),
        _record_hot_path_metrics=lambda *_args, **_kwargs: None,
    )
    result = asyncio.run(ChangeGovernanceService.reconcile_execution_tasks(service))
    counted = Counter({name: result[name] for name in COUNTS})
    return tuple(calls), tuple(sorted(counted.elements()))


def combinations():
    for status, state in itertools.product(PlanStatus, OPEN_STATES):
        for values in itertools.product((False, True), repeat=len(FLAGS)):
            flags = dict(zip(FLAGS, values))
            if flags["f3"] or not flags["intent"]:
                yield status, state, flags


class ReconcilerStateTests(unittest.TestCase):
    def test_an_applied_plan_does_not_end_an_open_f3_task(self):
        """A failed plan still does: F3 must not send its remaining steps."""

        waits = ((), ("pending",))
        for status, state, flags in combinations():
            if status not in ENDED:
                continue
            with self.subTest(status=status.value, state=state.value, **flags):
                if flags["intent"] and not flags["dispatched"]:
                    # Unchanged: a stored intent is not yet in the task.
                    expected = waits
                elif not flags["f3"] or status is not PlanStatus.APPLIED:
                    # Unchanged, and before any deadline.
                    expected = (("project",), ("failed",))
                elif not (flags["dispatched"] and flags["expired"]):
                    expected = waits
                elif flags["restart"]:
                    expected = (("restart_deadline",), ("manual_review_required",))
                else:
                    # The task then says manual review, the plan still applied.
                    expected = (("manual_review",), ("manual_review_required",))
                self.assertEqual(expected, decide(status, state, **flags))
                if not flags["intent"]:
                    # The same without F3: it is the task that says whose it is.
                    self.assertEqual(
                        expected, decide(status, state, runtime=False, **flags)
                    )

    def test_every_open_task_is_counted_once(self):
        for status, state, flags in combinations():
            with self.subTest(status=status.value, state=state.value, **flags):
                self.assertEqual(1, len(decide(status, state, **flags)[1]))


if __name__ == "__main__":
    unittest.main()
