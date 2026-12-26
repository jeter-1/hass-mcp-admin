"""HAMCP-873 (2.21.0 T2): the health counters of each operation count F3 plans.

``operational_administration`` built its dispatch counters from plan records
only. A plan applied through F3 keeps its dispatch facts in its F3 task, so a
verified backup, reload or restart read as "0 attempts, 0 successes". Each
case here applies one governed plan through the service on fake providers and
reads the health summary.
"""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.f3_runtime import dispatch_facts as projection  # noqa: E402
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
)
from tests import test_f3_runtime_integration as integration  # noqa: E402

SOURCE = "legacy_plans_and_f3_tasks"
NOTHING = (0, 0, 0, 0)


def counters(summary, operation):
    row = summary["operational_administration"]["operations"][operation]
    return (
        row["dispatch_attempts"],
        row["dispatch_successes"],
        row["pre_dispatch_failures"],
        row["post_dispatch_failures"],
    )


class _Counted:
    async def send(self, created):
        plan = await self._grant(await created)
        try:
            return await self.service.apply(plan["plan_id"], plan["plan_hash"])
        except Exception as error:  # a refusal is one of the counted endings
            return error

    async def assert_counts(self, operation, expected, *, source=SOURCE):
        """Both ways to build the summary agree, twice, and nothing leaks."""

        for summary in (
            self.service.health_summary(),
            await self.service.async_health_summary(),
            self.service.health_summary(),
            await self.service.async_health_summary(),
        ):
            operational = summary["operational_administration"]
            self.assertEqual(expected, counters(summary, operation))
            for other in operational["operations"]:
                if other != operation:
                    self.assertEqual(NOTHING, counters(summary, other), other)
            self.assertEqual(source, operational["counter_sources"]["dispatch"])
            self.assertNotIn("dispatch_operation_counts", summary["f3"] or {})
        return operational


def _without_inherited_tests(base):
    fixture = type("_" + base.__name__, (base,), {"__doc__": "Fixture only."})
    for name in dir(base):
        if name.startswith("test_"):
            setattr(fixture, name, None)
    return fixture


class LifecycleCounterTests(
    _Counted, _without_inherited_tests(integration.F3OperationalActivationTests)
):
    def reload(self):
        return self.service.create_reload_plan(reload_target="automation")

    async def test_nothing_applied_is_zero_with_its_source(self):
        await self.assert_counts("create_full_backup", NOTHING)

    async def test_reload_counts_one_attempt_and_one_success(self):
        await self.send(self.reload())
        await self.assert_counts(self.operation_of_last_task(), (1, 1, 0, 0))

    async def test_addon_restart_counts_one_attempt_and_one_success(self):
        await self.send(
            self.service.create_addon_restart_plan(addon_slug="local_test_addon")
        )
        await self.assert_counts(self.operation_of_last_task(), (1, 1, 0, 0))

    async def test_core_restart_counts_before_it_is_verified(self):
        await self.send(self.service.create_home_assistant_restart_plan())
        self.assertEqual("observing", self.last_task().state.value)
        await self.assert_counts(self.operation_of_last_task(), (1, 1, 0, 0))

    async def test_two_applies_of_one_operation_add_up(self):
        await self.send(self.reload())
        await self.send(self.service.create_reload_plan(reload_target="script"))
        await self.assert_counts(self.operation_of_last_task(), (2, 2, 0, 0))

    async def test_a_reload_never_sent_is_a_pre_dispatch_failure(self):
        self.lifecycle.mode = "pre_dispatch_failure"
        await self.send(self.reload())
        self.assertEqual("failed_pre_dispatch", self.last_task().state.value)
        await self.assert_counts(self.operation_of_last_task(), (0, 0, 1, 0))

    async def test_a_lost_response_is_an_attempt_and_not_a_success(self):
        self.lifecycle.mode = "ambiguous"
        await self.send(self.reload())
        await self.assert_counts(self.operation_of_last_task(), (1, 0, 0, 0))

    async def test_unreadable_f3_tasks_are_disclosed_not_reported_as_zero(self):
        await self.send(self.reload())
        operation = self.operation_of_last_task()
        with patch.object(
            self.runtime, "_dispatch_outcome_counts", return_value=None
        ):
            operational = await self.assert_counts(
                operation, NOTHING, source="legacy_plans_only_f3_unavailable"
            )
        self.assertEqual(0, operational["backup_applies_attempted"])

    async def test_a_storage_error_makes_the_f3_counts_unavailable(self):
        await self.send(self.reload())
        with patch.object(
            self.service.task_repository,
            "indexed_tasks",
            side_effect=ExecutionTaskStorageError("synthetic"),
        ):
            self.assertIsNone(self.runtime._dispatch_outcome_counts())

    async def test_without_an_f3_runtime_the_source_says_plans_only(self):
        self.service.f3_runtime = None
        summary = self.service.health_summary()
        self.assertEqual(
            "legacy_plans_only",
            summary["operational_administration"]["counter_sources"]["dispatch"],
        )

    async def test_the_counts_read_no_child_record_a_second_time(self):
        await self.send(self.reload())
        with patch.object(
            self.runtime,
            "dispatch_facts_for_task",
            wraps=self.runtime.dispatch_facts_for_task,
        ) as facts:
            self.runtime._dispatch_outcome_counts()
        self.assertEqual(1, facts.call_count)

    def last_task(self):
        return max(
            self.service.task_repository.list(), key=lambda task: task.created_at
        )

    def operation_of_last_task(self):
        return str(self.last_task().operation)


class BackupCounterTests(
    _Counted, _without_inherited_tests(integration.F3BackupActivationTests)
):
    OPERATION = "create_full_backup"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        # The shared fake's result lacks two fields of the real
        # NativeBackupResult; without them the answer is lost after sending.
        create = self.gateway.create_full_backup

        async def complete(*args, **kwargs):
            result = await create(*args, **kwargs)
            result.date = None
            result.size_bytes = None
            return result

        self.gateway.create_full_backup = complete

    def backup(self):
        return self.service.create_backup_plan(backup_name="F3 disposable")

    async def backup_counts(self, expected, *, attempted, source=SOURCE):
        operational = await self.assert_counts(
            self.OPERATION, expected, source=source
        )
        self.assertEqual(attempted, operational["backup_applies_attempted"])

    async def test_a_verified_backup_counts_one_attempt_and_one_success(self):
        result = await self.send(self.backup())
        self.assertEqual("succeeded_verified", result["task_state"])
        await self.backup_counts((1, 1, 0, 0), attempted=1)

    async def test_a_backup_refused_before_sending(self):
        self.gateway.mode = "reject_before_dispatch"
        await self.send(self.backup())
        await self.backup_counts((0, 0, 1, 0), attempted=0)

    async def test_a_backup_the_provider_refused(self):
        self.gateway.mode = "rejected"
        await self.send(self.backup())
        await self.backup_counts((1, 0, 0, 1), attempted=1)

    async def test_a_backup_that_was_answered_and_then_failed(self):
        self.gateway.verification = "failed"
        await self.send(self.backup())
        await self.backup_counts((1, 1, 0, 1), attempted=1)

    async def test_a_lost_answer_that_then_failed(self):
        self.gateway.mode = "ambiguous"
        self.gateway.verification = "failed"
        await self.send(self.backup())
        await self.backup_counts((1, 0, 0, 1), attempted=1)

    async def test_an_older_plan_and_an_f3_plan_are_each_counted_once(self):
        self.service.f3_runtime = None
        await self.send(self.backup())
        await self.backup_counts(
            (1, 1, 0, 0), attempted=1, source="legacy_plans_only"
        )
        self.service.f3_runtime = self.runtime
        await self.backup_counts((1, 1, 0, 0), attempted=1)
        await self.send(self.backup())
        await self.backup_counts((2, 2, 0, 0), attempted=2)


class OperationCountTests(unittest.TestCase):
    @staticmethod
    def parent(state, phase, *, sent, already_present=False, operation="op"):
        return (
            SimpleNamespace(operation=operation, state=state),
            SimpleNamespace(
                dispatch_phase=phase,
                provider_dispatch_occurred=sent,
                already_present=already_present,
            ),
        )

    def test_a_change_that_was_already_present_is_not_a_failure(self):
        self.assertEqual(
            {"op": dict.fromkeys(projection.OPERATION_COUNT_KEYS, 0)},
            projection.operation_counts(
                [
                    self.parent(
                        "failed_pre_dispatch",
                        "not_dispatched_pre_intent",
                        sent=False,
                        already_present=True,
                    )
                ]
            ),
        )

    def test_operations_are_kept_apart(self):
        answered = projection.PHASE_SENT_RESPONSE_RECEIVED
        counts = projection.operation_counts(
            [
                self.parent("succeeded_verified", answered, sent=True),
                self.parent(
                    "failed_post_dispatch", answered, sent=True, operation="other"
                ),
            ]
        )
        self.assertEqual([1, 1, 0, 0], list(counts["op"].values()))
        self.assertEqual([1, 1, 0, 1], list(counts["other"].values()))


if __name__ == "__main__":
    unittest.main()
