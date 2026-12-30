"""HAMCP-777: what a set-aside change keeps held, and what the caller reads.

Steps outside the five timed operations stay held until the whole add-on
backup is restored: configuration, helper states, add-on options, and undo
steps. The gateways are synthetic; nothing here talks to a Home Assistant.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp777_set_aside_steps as steps
from tests import test_hamcp797_missing_plan_passes as passes
from tests.test_hamcp777_set_aside_steps import timed
from tests import test_hamcp809_addon_options_service as addon_options

from ha_mcp_engineering.f3_runtime import pre_dispatch_reasons
from ha_mcp_engineering.f3_runtime.runtime import publish_set_aside_locks
from ha_mcp_engineering.governance.runtime import GovernanceRuntime
from ha_mcp_engineering.governance.task_storage import ExecutionTaskRepository

WHOLE_BACKUP = (
    "Restore the add-on backup from before the damage: the whole backup, not "
    "one file. Restore an add-on backup only when more than 24 hours have "
    "passed since that backup finished. If not, stop the add-on and wait "
    "before you restore. The add-on starts by itself after a restore."
)
HOURS = (0, 23.99, 24.01, 30, 480)


def set_aside_text(plan_id):
    return (
        f"Change {plan_id} is set aside because its stored record is damaged "
        "or cannot be used. It reserves a lock this operation needs. Nothing "
        "was sent for this step. "
    )


class _Configuration(passes._MissingPlan):
    """A start of the configuration fixture that does what the server does."""

    def start(self):
        root = self.root / "plans"
        self.addCleanup(publish_set_aside_locks, root, None)
        settings = SimpleNamespace(
            governance_path=str(root), governance_retention_days=90)
        plans, survey, _ = GovernanceRuntime._surveyed_plans(settings, ())
        tasks = ExecutionTaskRepository(
            root, retention_days=90, set_aside=survey.records)
        service_class = stranded.ChangeGovernanceService
        with patch.object(stranded, "ChangePlanRepository", lambda _root: plans), \
                patch.object(
                    stranded, "ChangeGovernanceService",
                    lambda *args, **options: service_class(
                        *args, task_repository=tasks, **options)):
            self._compose()
        self.runtime.prove_set_aside(survey)
        return survey

    async def pass_at(self, moment, trigger="periodic"):
        self.clock[0] = max(self.clock[0], moment)
        await self.runtime.recover_once(trigger)

    def releases(self):
        lines = (self.root / "audit.jsonl").read_text().splitlines()
        return sum(json.loads(line).get("event") == "f3_conflict_hold_released"
                   for line in lines)

    async def observing_script(self):
        task_id = await self._dispatch_script_observing(failed_reads=50)
        return self.child_of(task_id)

    async def observing_helper(self):
        task_id = await self._dispatch_helper_observing(failed_reads=50)
        return self.child_of(task_id)

    async def observing_undo(self):
        child_id, _path, _task_id = await self.sent_undo()
        return child_id

    def child_of(self, task_id):
        (declaration,) = self.runtime.children.declarations_for_task(task_id)
        return declaration["child_id"]

    def make_readable(self):
        self.gateway.watch = None
        self.gateway.fail_reads_after_write = 0
        self.gateway.__dict__.pop("read", None)

    async def assert_stays_held(self, child_id, which, damage):
        declaration = self.runtime.children.declaration(child_id)
        sent = datetime.fromisoformat(
            self.runtime.children.get(child_id)
            .dispatch_intent["committed_at"])
        path = (self.plan_path(declaration["plan_id"]) if which == "plan"
                else self.task_path(
                    declaration["public_task_id"]))
        steps.DAMAGES[damage](path, None)
        self.make_readable()
        self.start()
        rows, traffic = self.rows(child_id), self.traffic()
        self.assertTrue(rows)
        ended = self.runtime.children.get(child_id).terminal
        for hours in HOURS:
            await self.pass_at(
                sent + timedelta(hours=hours), "periodic" if hours else "startup")
            self.assertEqual(rows, self.rows(child_id))
            self.assertEqual(ended, self.runtime.children.get(child_id).terminal)
            self.assertEqual(0, self.releases())
            self.assertEqual(traffic, self.traffic())
            self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        return declaration["plan_id"]

    def assert_names(self, result, plan_id, way_out):
        """The answer has the whole text; the stored one is short but whole."""

        refusal = result["pre_dispatch_refusal"]
        self.assertEqual("lock_conflict", refusal["error_code"])
        self.assertEqual("lock_acquisition", refusal["check"])
        self.assertEqual(set_aside_text(plan_id) + way_out, refusal["detail"])
        stored = json.loads(self.task_path(result["task_id"]).read_text())
        kept = way_out.replace(WHOLE_BACKUP, short_rule())
        self.assertEqual(
            set_aside_text(plan_id) + kept,
            stored["verification_summary"]["pre_dispatch_refusal"]["detail"])

    async def refused(self, created):
        await self.approve(created)
        writes = len(self.gateway.writes())
        result = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(writes, len(self.gateway.writes()))
        self.assertEqual("failed_pre_dispatch", result["task_state"])
        return result


def short_rule():
    return ("Restore the whole add-on backup from before the damage, but only "
            "one that finished more than 24 hours ago.")


class StaysHeldTests(_Configuration):
    async def each(self, make, same):
        for which in ("plan", "task"):
            for damage in steps.DAMAGES:
                with self.subTest(record=which, damage=damage):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    plan_id = await self.assert_stays_held(
                        await make(), which, damage)
                    if same is not None:
                        result = await self.refused(await same())
                        self.assert_names(result, plan_id, WHOLE_BACKUP)

    async def test_a_script_step(self):
        await self.each(self.observing_script, self._script_plan)

    async def test_a_helper_step(self):
        await self.each(self.observing_helper, None)

    async def test_an_undo_step(self):
        await self.each(self.observing_undo, self.create_automation_plan)

    async def test_another_change_goes_out_once(self):
        for make in (self.observing_script, self.observing_helper):
            for which in ("plan", "task"):
                with self.subTest(step=make.__name__, record=which):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    child_id = await make()
                    await self.assert_stays_held(child_id, which, "corrupt")
                    rows = self.rows(child_id)
                    result, writes = await self._unrelated_apply()
                    self.assertEqual("succeeded_verified", result["task_state"])
                    self.assertEqual(1, writes)
                    self.assertEqual(rows, self.rows(child_id))


class AddonOptionsTests(steps._SetAside, timed._Own):
    """The sixth operation of this service is not one of the five timed ones."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        offered = patch.object(
            addon_options.service_module, "ADDON_ACTIONS_BEYOND_RESTART_OFFERED", True)
        offered.start()
        self.addCleanup(offered.stop)
        self.processes = 0

    def reset_supervisor(self):
        self.supervisor = addon_options.OptionsSupervisor()
        self.sent = self.forgotten = 0
        self.__dict__.pop("service", None)

    def gateways(self):
        self.processes += 1
        return {"lifecycle_gateway": addon_options.gateway(
            self.supervisor,
            process_instance_id=f"synthetic-process-{self.processes}")}

    def sends(self):
        return sum(item.route_key == "options"
                   for item in self.supervisor.requests) - self.forgotten

    def forget_sends(self, count):
        self.forgotten += self.sends() - count

    async def granted(self, service):
        return await self.grant(service, await self.create(service))

    def create(self, service):
        return service.create_addon_restart_plan(
            addon_slug=addon_options.SLUG, action="set_addon_options",
            changes=list(addon_options.CHANGE))

    async def test_an_ended_step_keeps_its_rows(self):
        for outcome in ("failed_pre_dispatch", "succeeded_verified", steps.MANUAL):
            self.reset_supervisor()
            self.service = await self.started(
                self.gateways()["lifecycle_gateway"])
            await self.make_ended(outcome)
            for which in ("plan", "task"):
                with self.subTest(outcome=outcome, record=which):
                    root = self.damaged_copy(which)
                    self.at(self.ended_at + timedelta(seconds=5))
                    service = self.start(root)
                    rows, sent = self.rows(service), self.sends()
                    self.assertTrue(rows)
                    await self.sweep(service, self.clock(), "startup")
                    for hours in HOURS:
                        await self.sweep(
                            service, max(self.clock(), self.ended_at
                                         + timedelta(hours=hours)))
                        self.assertEqual(rows, self.rows(service))
                        self.assertEqual(
                            outcome, self.step(service).normalized_outcome)
                    self.assertEqual(sent, self.sends())
                    self.assertEqual(0, self.release_entries(root))


class RefusalTextTests(steps._Reload):
    """The way out for a sent step of the five: it ends by itself."""

    async def test_a_sent_step_names_the_time(self):
        await self.make()
        for which in ("plan", "task"):
            with self.subTest(record=which):
                root = self.damaged_copy(which)
                service = self.start(root)
                await self.sweep(service, self.sent_at, "startup")
                plan = await self.granted(service)
                sent = self.sends()
                result = await service.apply(plan["plan_id"], plan["plan_hash"])
                self.assertEqual(sent, self.sends())
                self.assertEqual("failed_pre_dispatch", result["task_state"])
                self.assertEqual(
                    set_aside_text(self.plan_id)
                    + "That lock ends by itself 24 hours after the change was sent.",
                    result["pre_dispatch_refusal"]["detail"])

    async def test_an_ordinary_conflict_keeps_its_text(self):
        await self.make()
        root = self.damaged_copy(None)
        service = self.start(root)
        await self.sweep(service, self.sent_at, "startup")
        plan = await self.granted(service)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("lock_conflict", result["pre_dispatch_refusal"]["error_code"])
        self.assertEqual(
            pre_dispatch_reasons._CHECK_DETAILS["lock_acquisition"],
            result["pre_dispatch_refusal"]["detail"])


class RecoveryViewTests(steps._Reload):
    """What the recovery pass sees of a set-aside step."""

    async def test_a_checkpoint_that_names_the_step_is_dropped(self):
        await self.make()
        children = self.service.f3_runtime.children
        children.replace_active_recovery_checkpoint(
            expected=children.active_recovery_checkpoint(),
            next_checkpoint=children.active_recovery_checkpoint_for_candidates(
                [self.declaration]))
        for which in ("plan", "task"):
            for damage in steps.DAMAGES:
                with self.subTest(record=which, damage=damage):
                    root = self.damaged_copy(which, damage)
                    service = self.start(root)
                    runtime = service.f3_runtime
                    self.assertEqual(
                        [self.child_id], [
                            item["child_id"] for item in
                            runtime.children.active_recovery_checkpoint()
                            ["candidates"]])
                    for trigger in ("startup", "periodic"):
                        await self.sweep(service, self.sent_at, trigger)
                        self.assertTrue(
                            runtime.readiness_state()["execution_ready"])
                    found = runtime.children.active_recovery_checkpoint()
                    self.assertFalse(found and found["candidates"])

    async def test_listings_leave_the_step_out_and_reads_by_id_find_it(self):
        await self.make()
        first = (self.child_id, self.task_id)
        self.lifecycle.mode = "ok"
        self.lifecycle.verification_status = "verified"
        plan = await self._grant(
            await self.service.create_addon_restart_plan(
                addon_slug="local_test_addon"))
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        root = self.damaged_copy(None)
        steps.DAMAGES["corrupt"](self.stored(root, "task"), root)
        children = self.start(root).f3_runtime.children
        other = result["task_id"]
        self.assertEqual({other}, children.manifest_task_ids())
        (declared,) = children.all_declarations()
        self.assertEqual(other, declared["public_task_id"])
        (listed,) = children.list()
        self.assertNotEqual(children.get(first[0]), listed)
        self.assertEqual(1, children.health()["record_count"])
        page = children.recovery_declaration_page(limit=10)
        self.assertNotIn(first[0], repr(page))
        self.assertIn(declared["child_id"], repr(page))
        collected = await children.collect_health(
            SimpleNamespace(check=lambda: None, watch=lambda _path: None))
        self.assertEqual({other}, set(collected["manifests"]))
        self.assertEqual({declared["child_id"]}, set(collected["envelopes"]))
        (kept,) = children.declarations_for_task(first[1])
        self.assertEqual(first[0], kept["child_id"])
        self.assertIsNotNone(children.get(first[0]))


class UnreadableOldTaskTests(steps._Reload):
    """An older task without a manifest gets damaged while the server runs."""

    async def old_task(self):
        """A sent change of the older kind, still open."""

        runtime, self.service.f3_runtime = self.service.f3_runtime, None
        self.never_confirmed()
        plan = await self.granted(self.service)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.service.f3_runtime = runtime
        self.assertNotIn("failed", result["task_state"])
        self.assertIsNone(runtime.children.manifest_for_task(result["task_id"]))
        self.plan_id, self.task_id = plan["plan_id"], result["task_id"]
        self.lifecycle.mode = "ok"
        self.lifecycle.verification_status = "verified"
        return self.stored(self.service.repository.root, "task")

    async def other_change(self):
        plan = await self._grant(
            await self.service.create_addon_restart_plan(
                addon_slug="local_test_addon"))
        before = self.sends()
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        return result, self.sends() - before

    async def test_every_new_change_is_refused_until_a_restart(self):
        async def nothing():
            pass

        async def listed():
            self.service.task_repository.list()

        async def by_id():
            with self.assertRaises(Exception):
                self.service.task_repository.get(self.task_id)

        async def health():
            answer = await self.service.async_health_summary()
            self.assertEqual("degraded", answer["status"])
            self.assertEqual(
                [{"kind": "execution_task", "id": self.task_id, "state": "unusable"}],
                answer["damaged_records"])

        for found_by in (nothing, listed, by_id, health):
            with self.subTest(found_by=found_by.__name__):
                await self.asyncTearDown()
                await self.asyncSetUp()
                path = await self.old_task()
                path.write_text("{", encoding="utf-8")
                await found_by()
                for _ in range(3):
                    result, sent = await self.other_change()
                    self.assertEqual(0, sent)
                    self.assertEqual("failed_pre_dispatch", result["task_state"])
                    refusal = result["pre_dispatch_refusal"]
                    self.assertEqual("legacy_active_task_conflict",
                                     refusal["error_code"])
                    self.assertEqual(
                        "A stored task record could not be read, so it is not "
                        "known which locks it needs. Nothing was sent for this "
                        "step. Restart the add-on once. If this stays: "
                        + WHOLE_BACKUP, refusal["detail"])

    async def test_a_readable_old_task_keeps_its_text(self):
        await self.old_task()
        plan = await self.granted(self.service)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("failed_pre_dispatch", result["task_state"])
        self.assertEqual(
            pre_dispatch_reasons._CHECK_DETAILS["legacy_task_conflict"],
            result["pre_dispatch_refusal"]["detail"])

    async def test_a_damaged_task_with_its_manifest_stops_nobody_else(self):
        await self.make()
        self.stored(self.source, "task").write_text("{", encoding="utf-8")
        self.lifecycle.mode = "ok"
        self.lifecycle.verification_status = "verified"
        result, sent = await self.other_change()
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assertEqual(1, sent)


for _name in dir(steps._Reload):
    # The timed cases of the base class have their own module.
    if _name.startswith("test_"):
        for _class in (RefusalTextTests, RecoveryViewTests, UnreadableOldTaskTests):
            if _name not in vars(_class):
                setattr(_class, _name, None)
# A leftover name would load the last class a second time.
del _class


if __name__ == "__main__":
    unittest.main()
