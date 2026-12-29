"""HAMCP-937: what a refused new plan costs the older ones.

A new plan replaces the open plans for the same target. One stored plan that
cannot be read refuses the new one, whatever its target. So all the older
plans are read and judged first, and only then is one closed. Otherwise the
refusal costs a healthy plan its approval, and nothing takes its place.

A write that fails later can still leave an older plan closed; the last class
says which. Synthetic plans and adapters only; offline.
"""

from __future__ import annotations

from datetime import timedelta
import errno
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from tests import test_governance as governance  # noqa: E402
from tests import test_hamcp779_creation_gate as gate  # noqa: E402
from tests import test_hamcp937_passing_read_error as reads  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanStorageError,
)

WAITING, APPROVED = PlanStatus.AWAITING_APPROVAL, PlanStatus.APPROVED


def changed(before, after):
    """The files that are new, gone or not what they were."""

    return {Path(name).name for name in before.keys() | after.keys()
            if before.get(name) != after.get(name)}


class Notices:
    """The approval notifications, as far as the service uses them."""

    def __init__(self):
        self.seen = []

    def observe(self, plan, event, **_more):
        self.seen.append((plan.plan_id, event))

    def status_for(self, _challenge_id):
        return "not_configured"


class CreatorTests(unittest.IsolatedAsyncioTestCase):
    """All seven creators, each in the set-up of its own tests.

    A healthy plan waits for its approval or has it; the plan that cannot be
    read has another target and is met before or after the healthy one.
    """

    async def check(self, case, make, sent, service=None):
        """``make`` creates a plan; ``sent`` is what reached the target."""

        await case.asyncSetUp()
        try:
            self.service = service(case) if service else case.service
            self.root = self.service.repository.root.parent
            self.make, self.sent = make, sent
            for state in (WAITING, APPROVED):
                for minutes in (-1, 1):
                    with self.subTest(state=state, unreadable_made=minutes):
                        await self.check_one(state, minutes)
        finally:
            await case.asyncTearDown()

    async def check_one(self, state, minutes):
        good = await self.made()
        bad = await self.unrelated(minutes)
        await self.approval(good, state)
        good = good["plan_id"]
        self.assertEqual(state, self.status(good))
        # The newest plan is met first.
        self.assertEqual(
            [good, bad] if minutes < 0 else [bad, good],
            [plan_id for plan_id in self.service.repository.active_plan_ids()
             if plan_id in (good, bad)])

        self.service.approval_notifications = notices = Notices()
        before, sent = self.everything(), self.sent()
        with reads.unreadable(bad, OSError(errno.EIO, "made up")) as met:
            for _ in range(2):
                with self.assertRaises(GovernanceError) as refused:
                    await self.made()
                self.assertEqual(ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                                 refused.exception.code)
        self.assertTrue(met)
        # Records with their approvals, tasks and the audit log.
        self.assertEqual(set(), changed(before, self.everything()))
        self.assertEqual([], notices.seen)
        self.assertEqual(sent, self.sent())

        # The disk is good again: a normal replacement.
        new = (await self.made())["plan_id"]
        self.assertEqual(
            (PlanStatus.SUPERSEDED, WAITING, WAITING),
            (self.status(good), self.status(new), self.status(bad)))
        self.assertEqual(sent, self.sent())

    async def made(self):
        created = await self.make()
        return created.get("plan", created)

    async def unrelated(self, minutes):
        """An open plan for another target, made earlier or later."""

        now = self.service.now()
        return (await ChangeGovernanceService(
            self.service.repository, governance.FakeGateway(),
            now=lambda: now + timedelta(minutes=minutes),
        ).create_plan(
            title="Made-up title", description="Made-up change",
            operation="create_automation", automation_id="made_up_other",
            proposed_config=dict(governance.CURRENT),
        ))["plan_id"]

    async def approval(self, plan, state):
        asked = self.service.approve(plan["plan_id"], plan["plan_hash"])
        while state == APPROVED and asked["status"] == "approval_pending":
            _, csrf = await self.service.issue_external_csrf(
                plan["plan_id"], asked["challenge_id"])
            asked = await self.service.decide_external_approval(
                plan_id=plan["plan_id"], challenge_id=asked["challenge_id"],
                expected_plan_hash=plan["plan_hash"],
                approval_kind="apply",
                approval_action=asked["approval_action"],
                csrf_nonce=csrf, decision="approve",
                approver_principal="home_assistant_admin_ingress:made-up",
            )

    def status(self, plan_id):
        return self.service.repository.read_for_inspection(plan_id).status

    def everything(self):
        """A dashboard change writes its content file before it looks at the
        older plans, so that folder alone is left out."""

        return {name: data for name, data in gate.file_bytes(self.root).items()
                if "dashboard_artifacts" not in Path(name).parts}

    async def operational(self, family):
        case = gate.OperationalGateTests()
        gateways, create = case.creators()[family]
        target = next(iter(gateways.values()))
        await self.check(
            case, lambda: create(self.service), lambda: target.dispatch_count,
            lambda case: case.service(**gateways))

    async def test_backup(self):
        await self.operational("backup")

    async def test_helper_state(self):
        await self.operational("helper_state")

    async def test_reload(self):
        await self.operational("reload")

    async def test_restart(self):
        await self.operational("restart")

    async def test_input_select(self):
        case = gate.InputSelectGateTests()
        await self.check(case, case.create_select, lambda: list(case.sent()))

    async def test_dashboard(self):
        case = gate.DashboardGateTests()
        await self.check(
            case, case.create, lambda: case.dashboard.write_count)

    async def test_automation(self):
        case = gate.AutomationGateTests()
        await self.check(case, case.create, lambda: case.gateway.writes)

    async def test_configuration(self):
        case = gate.ConfigurationGateTests()
        await self.check(
            case, case.create_automation_plan,
            lambda: [call for call in case.gateway.calls
                     if call[0] == "write"])


class OlderPlanTests(reads.ServiceCase):
    """What the first look at an older plan may and may not do."""

    async def asyncSetUp(self):
        await self._start()

    async def asyncTearDown(self):
        await self._stop()

    def bytes_of(self, plan_id):
        return {path: data for path, data in
                reads.files_below(self.root).items() if path.stem == plan_id}

    async def test_an_older_plan_past_its_time_is_not_closed_by_a_refusal(self):
        bad = await self.waiting(self.OTHER)
        self.clock.value += timedelta(minutes=1)
        old = await self.waiting()
        self.assertEqual(
            (old, bad), tuple(self.service.repository.active_plan_ids()))
        self.clock.value += timedelta(days=2)
        before = reads.files_below(self.root)
        with reads.unreadable(bad, OSError(errno.EIO, "made up")):
            with self.assertRaises(GovernanceError):
                await self.new_plan()
        self.assertEqual(
            set(), changed(before, reads.files_below(self.root)))
        self.assertEqual(WAITING, self.stored(old).status)
        # The next request that is not refused closes it as what it is.
        await self.new_plan()
        self.assertEqual(PlanStatus.EXPIRED, self.stored(old).status)

    async def two_for_one_target(self):
        """In the order in which a new plan meets them: newest first."""

        older = await self.waiting()
        self.clock.value += timedelta(minutes=1)
        with patch.object(self.service, "_supersede_prior"):
            return await self.waiting(), older

    def snapshot_refusal(self, plan_id, code):
        """The check that stands beside the load refuses, not the one in it:
        what an approval allows can change between the two."""

        service, met = self.service, []
        load, check = service._load, service._require_policy_snapshot
        loading = []

        def loaded(*args, **kwargs):
            loading.append(True)
            try:
                return load(*args, **kwargs)
            finally:
                loading.pop()

        def checked(plan, *args, **kwargs):
            if plan.plan_id == plan_id and not loading:
                met.append(code)
                raise GovernanceError(code)
            return check(plan, *args, **kwargs)

        return met, patch.multiple(
            service, _load=loaded, _require_policy_snapshot=checked)

    async def test_authority_that_does_not_hold_leaves_the_plan_as_it_is(self):
        for code in (ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                     ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
                     ErrorCode.APPROVAL_PRINCIPAL_MISMATCH,
                     ErrorCode.APPROVAL_SEQUENCE_FAILURE):
            with self.subTest(code=code):
                old = await self.waiting()
                before = self.bytes_of(old)
                met, refusing = self.snapshot_refusal(old, code)
                with refusing:
                    new = await self.new_plan()
                self.assertEqual([code], met)
                self.assertEqual(before, self.bytes_of(old))
                self.assertEqual(WAITING, self.stored(new).status)

    async def test_any_other_answer_comes_before_the_first_plan_is_closed(self):
        first, second = await self.two_for_one_target()
        self.assertEqual(
            (first, second), tuple(self.service.repository.active_plan_ids()))
        before = reads.files_below(self.root)
        code = ErrorCode.CHANGE_PLAN_STORAGE_ERROR
        met, refusing = self.snapshot_refusal(second, code)
        with refusing, self.assertRaises(GovernanceError) as refused:
            await self.new_plan()
        self.assertEqual(([code], code), (met, refused.exception.code))
        self.assertEqual(
            set(), changed(before, reads.files_below(self.root)))
        await self.new_plan()
        for plan_id in (first, second):
            self.assertEqual(PlanStatus.SUPERSEDED, self.stored(plan_id).status)

    async def test_each_older_plan_is_read_once(self):
        """The pinned count of HAMCP-738 has no older plan for its target."""

        old = await self.two_for_one_target()
        other = await self.waiting(self.OTHER)
        load, read = self.service._load, []

        def loaded(plan_id, *args, **kwargs):
            read.append(plan_id)
            return load(plan_id, *args, **kwargs)

        with patch.object(self.service, "_load", loaded):
            await self.new_plan()
        self.assertCountEqual([other, *old], read)
        for plan_id in old:
            self.assertEqual(PlanStatus.SUPERSEDED, self.stored(plan_id).status)


class FailedWriteTests(reads.ServiceCase):
    """Two older plans, each closed by two writes, and one write fails."""

    asyncSetUp = OlderPlanTests.asyncSetUp
    asyncTearDown = OlderPlanTests.asyncTearDown
    two_for_one_target = OlderPlanTests.two_for_one_target

    async def test_the_plans_before_the_failed_write_stay_closed(self):
        # The first write of a plan closes it, the second names the reason.
        for failed, closed in ((1, 0), (2, 1), (3, 1), (4, 2)):
            with self.subTest(failed=failed):
                await self.asyncTearDown()
                await self.asyncSetUp()
                old = await self.two_for_one_target()
                other = await self.waiting(self.OTHER)
                before = reads.files_below(self.root)
                store, writes = self.service.repository, []
                save = store.save

                def write(plan, *args, **kwargs):
                    writes.append(plan.plan_id)
                    if len(writes) == failed:
                        raise ChangePlanStorageError("made up")
                    return save(plan, *args, **kwargs)

                with patch.object(store, "save", write):
                    with self.assertRaises(GovernanceError) as refused:
                        await self.new_plan()
                self.assertEqual(
                    ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                    refused.exception.code)
                self.assertEqual(
                    [old[0], old[0], old[1], old[1]][:failed], writes)
                self.assertEqual(
                    [PlanStatus.SUPERSEDED] * closed
                    + [WAITING] * (2 - closed),
                    [self.stored(plan_id).status for plan_id in old])
                # The new plan is not stored and no other record changed.
                after = reads.files_below(self.root)
                self.assertEqual(before.keys(), after.keys())
                self.assertEqual({f"{plan_id}.json" for plan_id in old[:closed]},
                                 changed(before, after))
                self.assertEqual({other, *old[closed:]}, self.on_the_page())
                # Once writes work again, the same request succeeds.
                new = await self.new_plan()
                self.assertEqual(
                    [PlanStatus.SUPERSEDED] * 2 + [WAITING],
                    [self.stored(plan_id).status for plan_id in (*old, new)])


if __name__ == "__main__":
    unittest.main()
