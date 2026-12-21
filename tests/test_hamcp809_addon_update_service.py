"""HAMCP-809 (2.19.0 A2 d): governed add-on update end to end.

``create_addon_restart_plan(action="update")`` plans one native update of
another add-on and requires ``acknowledge_version_relation``: the installed
version, latest version and relation the caller read. The plan is externally
approved and applied through the governance service, with and without the F3
runtime: an add-on-only backup first, then one update POST, then a four-way
version read-back. Supervisor and Core are in-process fakes.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from html import escape
from pathlib import Path
import sys
import unittest
import unittest.mock


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.approval_web import _render_review  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as runtime_module  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    MANUAL_RESTORE_TEXT,
    UNBOUND_TARGET_WINDOW_TEXT,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalError,
)

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    SELF,
    UPSTREAM_SLUG,
    info,
)
from tests.test_hamcp809_addon_restart_service import (  # noqa: E402
    _ServiceHarness,
    _with_f3,
)
from tests.test_hamcp809_addon_update import (  # noqa: E402
    SLUG,
    Harness,
    UpdatingSupervisor,
    record,
)


ACK = {
    "installed_version": "1.0.0",
    "latest_version": "1.1.0",
    "version_relation": "newer_available",
}
UPDATE_POST = ("/store/addons/{}/update", (SLUG,))


class GovernedAddonUpdateTests(_ServiceHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.h = Harness()
        self.supervisor = self.h.supervisor

    async def planned(self, ack=None):
        service = await self.started(self.h.gateway())
        created = await service.create_addon_restart_plan(
            addon_slug=SLUG,
            action="update",
            acknowledge_version_relation=dict(ack or ACK),
        )
        return service, created

    async def granted(self):
        service, created = await self.planned()
        return service, await self.grant(service, created)

    def backups_sent(self):
        return list(self.h.native.sent)

    async def test_plan_binds_the_versions_backup_and_disclosure(self):
        service, created = await self.planned()
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operation.value, "update_addon")
        self.assertEqual(persisted.target_id, SLUG)
        self.assertEqual(persisted.operational.provider, sa.PROVIDER_ID)
        self.assertEqual(
            persisted.operational.provider_capability_evidence,
            sa.provider_evidence("update"),
        )
        baseline = persisted.operational.baseline
        for field, value in ACK.items():
            self.assertEqual(baseline[field], value)
        self.assertEqual(baseline["store_freshness"], "unknown")
        self.assertEqual(baseline["unbound_target_window"], UNBOUND_TARGET_WINDOW_TEXT)
        self.assertEqual(persisted.risk.level.value, "high")
        self.assertIn(UNBOUND_TARGET_WINDOW_TEXT, persisted.warnings)
        self.assertIn(MANUAL_RESTORE_TEXT, persisted.warnings)
        self.assertIn("Update", persisted.title)
        self.assertEqual(persisted.policy_decision.policy_class.value, "elevated_admin")
        # Planning sends nothing and makes no backup.
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.backups_sent(), [])

    async def test_the_approval_page_shows_the_versions_and_window(self):
        # A2-R1-03: the page shows what the update is from and to, and why
        # the installed version is known only from the read-back.
        service, created = await self.planned()
        rows = created["plan"]["dry_run_results"]["changed_fields"]
        self.assertEqual(
            rows,
            [
                {"field": "version", "before": "1.0.0", "after": "1.1.0"},
                {
                    "field": "version relation (latest to installed)",
                    "before": "",
                    "after": "newer_available",
                },
            ],
        )
        plan = created["plan"]
        pending = service.approve(plan["plan_id"], plan["plan_hash"])
        review, csrf = await service.issue_external_csrf(
            plan["plan_id"], pending["challenge_id"]
        )
        html = _render_review("", review, csrf)
        self.assertIn("<td>version</td><td>1.0.0</td><td>1.1.0</td>", html)
        self.assertIn("<td>newer_available</td>", html)
        for text in (UNBOUND_TARGET_WINDOW_TEXT, MANUAL_RESTORE_TEXT):
            self.assertIn(escape(text), html)

    async def test_the_acknowledgement_is_required_exact_and_update_only(self):
        service = await self.started(self.h.gateway())
        refused = {
            "update_without_ack": ("update", None),
            "update_missing_field": (
                "update",
                {k: v for k, v in ACK.items() if k != "version_relation"},
            ),
            "update_extra_field": ("update", ACK | {"backup": "true"}),
            "update_non_string": ("update", ACK | {"latest_version": 110}),
            "update_empty": ("update", ACK | {"installed_version": ""}),
            "update_not_object": ("update", "1.0.0 -> 1.1.0"),
            "restart_with_ack": ("restart", ACK),
            "start_with_ack": ("start", ACK),
            "stop_with_ack": ("stop", ACK),
        }
        for name, (action, ack) in refused.items():
            with self.subTest(case=name):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=SLUG,
                        action=action,
                        acknowledge_version_relation=ack,
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                )
                self.assertEqual(
                    raised.exception.details["failure_category"],
                    "invalid_request",
                )
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(self.repository.list(), [])

    async def test_an_acknowledgement_of_other_versions_is_stale(self):
        service = await self.started(self.h.gateway())
        for field, value in (
            ("installed_version", "0.9.0"),
            ("latest_version", "1.2.0"),
            ("version_relation", "not_comparable"),
        ):
            with self.subTest(field=field):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=SLUG,
                        action="update",
                        acknowledge_version_relation=ACK | {field: value},
                    )
                self.assertEqual(
                    raised.exception.code, ErrorCode.STALE_TARGET_STATE
                )
                self.assertEqual(
                    raised.exception.details["failure_category"],
                    "version_acknowledgement_mismatch",
                )
        self.assertEqual(self.repository.list(), [])
        self.assertEqual(self.supervisor.posts, [])

    async def test_no_offered_update_is_refused(self):
        for name, addon in {
            "no_update": {"available": False},
            "same_version": {"latest": "1.0.0", "available": True},
            "store_older": {"latest": "0.9.0", "available": True},
        }.items():
            with self.subTest(case=name):
                self.h = Harness(**addon)
                self.supervisor = self.h.supervisor
                service = await self.started(self.h.gateway())
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=SLUG,
                        action="update",
                        acknowledge_version_relation=ACK,
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                )
                self.assertEqual(
                    raised.exception.details["failure_category"],
                    "target_state_invalid",
                )

    async def test_self_is_never_updated(self):
        # D53: refused before any request; never routed to the self-restart.
        for target in ("self", "SELF", "Self", SELF.slug):
            with self.subTest(target=target):
                self.h = Harness()
                self.h.supervisor.addons = {SELF.slug: info(SELF.slug)}
                self.supervisor = self.h.supervisor
                service = await self.started(self.h.gateway())
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=target,
                        action="update",
                        acknowledge_version_relation=ACK,
                    )
                self.assertEqual(
                    raised.exception.details["failure_category"],
                    "self_target_refused",
                )
                self.assertEqual(self.supervisor.requests, [])
                self.assertEqual(self.backups_sent(), [])
        self.assertEqual(self.repository.list(), [])

    async def test_the_upstream_addon_is_never_updated(self):
        self.h.supervisor.addons = {UPSTREAM_SLUG: info(UPSTREAM_SLUG)}
        service = await self.started(self.h.gateway())
        with self.assertRaises(GovernanceError) as raised:
            await service.create_addon_restart_plan(
                addon_slug=UPSTREAM_SLUG,
                action="update",
                acknowledge_version_relation=ACK,
            )
        self.assertEqual(
            raised.exception.code, ErrorCode.OPERATIONAL_CONTRACT_MISMATCH
        )
        self.assertEqual(self.supervisor.requests, [])

    async def test_apply_backs_up_then_sends_one_update_and_verifies(self):
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assert_applied(result)
        self.assertEqual(self.backups_sent()[0][1], SLUG)
        self.assertEqual(len(self.backups_sent()), 1)
        self.assertEqual(self.supervisor.posts, [UPDATE_POST])
        events = self.h.events
        self.assertLess(events.index("backup:send"), events.index("backup:verify"))
        self.assertEqual(self.supervisor.addons[SLUG]["version"], "1.1.0")
        self.assert_backup_recorded(service, plan, result)
        await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(len(self.supervisor.posts), 1)
        self.assertEqual(len(self.backups_sent()), 1)

    def assert_applied(self, result):
        self.assertEqual(result["status"], "applied", result)

    def assert_backup_recorded(self, service, plan, result):
        persisted = self.repository.get(plan["plan_id"])
        dispatch = persisted.operational.dispatch
        self.assertIs(dispatch["update_sent"], True)
        self.assertEqual(dispatch["update_outcome"], "update_accepted")
        self.assertEqual(
            dispatch["pre_update_backup"]["backup_id"], "synthetic-backup-1"
        )
        evidence = persisted.operational.verification.evidence
        self.assertEqual(evidence["outcome_class"], "updated")
        self.assertEqual(evidence["pre_update_backup_id"], "synthetic-backup-1")
        self.assertEqual(
            evidence["unbound_target_window"], UNBOUND_TARGET_WINDOW_TEXT
        )

    async def test_drift_before_apply_refuses_with_no_backup_and_no_post(self):
        for name, change in {
            "installed_changed": {"version": "1.0.5"},
            "latest_moved": {"version_latest": "1.2.0"},
            "update_withdrawn": {"update_available": False},
            "renamed": {"name": "Other add-on"},
        }.items():
            with self.subTest(case=name):
                self.h = Harness()
                self.supervisor = self.h.supervisor
                service, plan = await self.granted()
                self.supervisor.addons[SLUG].update(change)

                await self.assert_refused_before_dispatch(service, plan)

                self.assertEqual(self.supervisor.posts, [])
                self.assertEqual(self.backups_sent(), [])

    async def assert_refused_before_dispatch(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertIn(
            raised.exception.code,
            {
                ErrorCode.STALE_TARGET_STATE,
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
            },
        )
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)
        return raised.exception

    async def test_a_moved_latest_version_is_stale_at_the_service_preflight(self):
        # The service's own fresh read refuses before the gateway is asked
        # to dispatch, so the gateway's drift check is a second line only.
        # The installed version is part of the add-on identity check, so a
        # moved latest version is the case only the version binding sees.
        service, plan = await self.granted()
        self.supervisor.addons[SLUG]["version_latest"] = "1.2.0"

        await self.assert_stale_at_preflight(service, plan)

        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.backups_sent(), [])

    async def assert_stale_at_preflight(self, service, plan):
        error = await self.assert_refused_before_dispatch(service, plan)
        self.assertEqual(error.code, ErrorCode.STALE_TARGET_STATE)
        self.assertEqual(error.details["failure_category"], "stale_target_state")

    async def test_no_supervised_backup_or_a_busy_manager_refuses_first(self):
        for name in ("core_agent", "busy"):
            with self.subTest(case=name):
                self.h = Harness()
                self.supervisor = self.h.supervisor
                service, plan = await self.granted()
                if name == "core_agent":
                    self.h.native.inputs = replace(
                        self.h.native.inputs, agent_id="backup.local"
                    )
                else:
                    self.h.backups.operation_state = "create_backup"

                await self.assert_refused_before_dispatch(service, plan)

                self.assertEqual(self.backups_sent(), [])
                self.assertEqual(self.supervisor.posts, [])

    async def test_a_failed_backup_never_updates(self):
        for name in ("rejected", "failed_readback"):
            with self.subTest(case=name):
                self.h = Harness()
                self.supervisor = self.h.supervisor
                if name == "rejected":
                    self.h.native.send_failure = NativeOperationalError(
                        "operation_rejected", dispatched=True
                    )
                else:
                    self.h.backups.verdicts = ["failed"]
                service, plan = await self.granted()

                await self.assert_stopped_before_update(service, plan)

                self.assertEqual(self.supervisor.posts, [])
                persisted = self.repository.get(plan["plan_id"])
                dispatch = persisted.operational.dispatch
                self.assertIs(dispatch["update_sent"], False)
                self.assertEqual(
                    dispatch["update_outcome"], "pre_update_backup_failed"
                )

    async def assert_stopped_before_update(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(
            raised.exception.code, ErrorCode.OPERATIONAL_VERIFICATION_FAILED
        )
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.verification.status, "failed")
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 1)

    async def test_a_backup_that_never_settles_never_updates(self):
        self.h.backups.verdicts = ["pending"]
        service, plan = await self.granted()

        await self.assert_stopped_before_update(service, plan)

        self.assertEqual(self.supervisor.posts, [])
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(
            persisted.operational.dispatch["update_outcome"],
            "pre_update_backup_unconfirmed",
        )

    async def test_drift_during_the_backup_sends_no_update(self):
        def move():
            self.supervisor.addons[SLUG]["version_latest"] = "1.2.0"

        self.h.native.on_send = move
        service, plan = await self.granted()

        await self.assert_stopped_before_update(service, plan)

        self.assertEqual(len(self.backups_sent()), 1)
        self.assertEqual(self.supervisor.posts, [])
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(
            persisted.operational.dispatch["update_outcome"], "target_drift"
        )
        self.assertEqual(
            persisted.operational.dispatch["pre_update_backup"]["backup_id"],
            "synthetic-backup-1",
        )

    async def test_an_unchanged_version_after_a_lost_response_stays_pending(self):
        self.supervisor.post_failure = sa.TransportFailure(sent=True, timeout=True)
        service, plan = await self.granted()

        applied = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assert_not_settled(service, plan)
        self.supervisor.post_failure = None
        self.supervisor.addons[SLUG].update(
            {"version": "1.1.0", "update_available": False}
        )
        await self.settle(service)
        self.assert_verified(service, plan, applied)
        self.assertEqual(self.supervisor.posts, [UPDATE_POST])

    def assert_not_settled(self, service, plan):
        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(persisted.status.value, "failed")
        self.assertEqual(persisted.operational.verification.status, "pending")

    async def settle(self, service):
        await service.reconcile_operational_plans(trigger="periodic")

    def assert_verified(self, service, plan, applied):
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.status.value, "applied")
        self.assertEqual(persisted.operational.verification.status, "verified")

    async def test_normalization_holds_the_update_evidence(self):
        service, created = await self.planned()
        plan = self.repository.get(created["plan"]["plan_id"])
        service._require_current_normalization(plan)
        exact = sa.provider_evidence("update")
        constraints = exact["argument_constraints"]
        variants = {
            "restart_evidence": sa.provider_evidence("restart"),
            "start_evidence": sa.provider_evidence("start"),
            "action_changed": exact
            | {"argument_constraints": constraints | {"action": "restart"}},
            "extra_key": exact
            | {"argument_constraints": constraints | {"backup": True}},
        }
        for name, evidence in variants.items():
            with self.subTest(variant=name):
                self.assert_contract_mismatch(
                    service,
                    replace(
                        plan,
                        operational=replace(
                            plan.operational,
                            provider_capability_evidence=evidence,
                        ),
                    ),
                )
        with self.subTest(variant="legacy_provider"):
            self.assert_contract_mismatch(
                service,
                replace(
                    plan,
                    operational=replace(
                        plan.operational,
                        provider="upstream_operational_lifecycle",
                    ),
                ),
            )

    def assert_contract_mismatch(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            service._require_current_normalization(plan)
        self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
        self.assertEqual(
            raised.exception.details["reason"],
            "operational_plan_contract_mismatch",
        )

    async def test_update_and_restart_share_one_addon_lock(self):
        service, update = await self.granted()
        restart = await self.grant(
            service,
            await service.create_addon_restart_plan(addon_slug=SLUG),
        )
        key = service_module._lifecycle_lock_key(
            self.repository.get(restart["plan_id"])
        )
        self.assertEqual(
            key,
            service_module._lifecycle_lock_key(
                self.repository.get(update["plan_id"])
            ),
        )
        async with service._target_locks.setdefault(key, asyncio.Lock()):
            with self.assertRaises(GovernanceError) as raised:
                await service.apply(update["plan_id"], update["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.CHANGE_IN_PROGRESS)
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.backups_sent(), [])


class VanishingUpdateSupervisor(UpdatingSupervisor):
    """Hides the add-on right after its update POST is answered."""

    async def __call__(self, request):
        result = await super().__call__(request)
        if request.method == "POST" and request.route_key == "update":
            self.addons.pop(request.values[0])
        return result


class F3AddonUpdateTests(GovernedAddonUpdateTests):
    """The same update plans through the F3 runtime."""

    def service(self, lifecycle):
        return _with_f3(self, super().service(lifecycle), lifecycle)

    def assert_applied(self, result):
        self.assertEqual(result["task_state"], "succeeded_verified", result)

    def assert_backup_recorded(self, service, plan, result):
        task = service.get_execution_task(result["task_id"])
        self.assertEqual(task["state"], "succeeded_verified", task)
        # A2-R1-05: the public task result names the backup to restore by
        # hand and the four versions read back.
        outcome = self.public_outcome(service, result)
        self.assertEqual(outcome["operation"], "update_addon")
        self.assertEqual(
            outcome["dispatch"],
            {
                "outcome": "update_accepted",
                "failure_category": None,
                "update_sent": True,
                "provider_response_received": True,
                "pre_update_backup_id": "synthetic-backup-1",
                "pre_update_backup_content_check": "holds_installed_version",
            },
        )
        readback = outcome["readback"]
        self.assertEqual(readback["status"], "verified")
        self.assertEqual(readback["outcome_class"], "updated")
        self.assertEqual(
            readback["versions"],
            {
                "plan_installed": "1.0.0",
                "plan_latest": "1.1.0",
                "post_installed": "1.1.0",
                "post_latest": "1.1.0",
            },
        )
        self.assertEqual(readback["pre_update_backup_id"], "synthetic-backup-1")
        self.assertIs(readback["manual_restore_required"], False)
        self.assertEqual(
            readback["manual_restore_mechanism"],
            "manual_restore_from_pre_update_backup",
        )

    def public_outcome(self, service, result):
        """The child's outcome from get_execution_task alone."""

        task = service.get_execution_task(result["task_id"])
        (child,) = task["f3_children"]
        return child["operational_outcome"]

    async def test_an_unexpected_version_is_named_in_the_public_result(self):
        self.supervisor.install = "1.0.5"
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertNotEqual(result["task_state"], "succeeded_verified", result)
        readback = self.public_outcome(service, result)["readback"]
        self.assertEqual(readback["status"], "failed")
        self.assertEqual(readback["outcome_class"], "other_version")
        self.assertEqual(
            readback["mismatch_fields"], ["installed_version_unexpected"]
        )
        self.assertEqual(readback["versions"]["post_installed"], "1.0.5")
        self.assertEqual(readback["versions"]["plan_latest"], "1.1.0")
        self.assertEqual(readback["pre_update_backup_id"], "synthetic-backup-1")
        self.assertIs(readback["manual_restore_required"], True)
        self.assertEqual(
            readback["manual_restore_mechanism"],
            "manual_restore_from_pre_update_backup",
        )

    async def test_an_unchanged_update_requires_no_restore(self):
        # A2-R2-02: Supervisor answered and nothing was installed; the
        # backup is still named as the mechanism, but no restore is needed.
        self.supervisor.install = "1.0.0"
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        readback = self.public_outcome(service, result)["readback"]
        self.assertEqual(readback["status"], "failed")
        self.assertEqual(readback["outcome_class"], "unchanged")
        self.assertIs(readback["manual_restore_required"], False)
        self.assertEqual(
            readback["manual_restore_mechanism"],
            "manual_restore_from_pre_update_backup",
        )

    async def test_an_unreadable_update_leaves_the_restore_need_unknown(self):
        self.supervisor.__class__ = VanishingUpdateSupervisor
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        readback = self.public_outcome(service, result)["readback"]
        self.assertEqual(readback["status"], "pending")
        self.assertEqual(readback["mismatch_fields"], ["addon_unavailable"])
        self.assertIsNone(readback["manual_restore_required"])
        self.assertEqual(readback["pre_update_backup_id"], "synthetic-backup-1")

    async def test_a_stop_after_the_backup_names_it_in_the_public_result(self):
        def move():
            self.supervisor.addons[SLUG]["version_latest"] = "1.2.0"

        self.h.native.on_send = move
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        dispatch = self.public_outcome(service, result)["dispatch"]
        self.assertEqual(dispatch["outcome"], "target_drift")
        self.assertIs(dispatch["update_sent"], False)
        self.assertEqual(dispatch["pre_update_backup_id"], "synthetic-backup-1")

    async def test_a_lost_update_response_is_public_and_unconfirmed(self):
        self.supervisor.post_failure = sa.TransportFailure(sent=True, timeout=True)
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        outcome = self.public_outcome(service, result)
        self.assertIs(outcome["dispatch"]["update_sent"], True)
        self.assertIs(outcome["dispatch"]["provider_response_received"], False)
        self.assertEqual(outcome["readback"]["status"], "pending")
        self.assertEqual(
            outcome["readback"]["outcome_class"], "unchanged_unconfirmed"
        )
        self.assertEqual(
            outcome["readback"]["pre_update_backup_id"], "synthetic-backup-1"
        )
        # A2-R2-02: the update may still be running; the need is unknown.
        self.assertIsNone(outcome["readback"]["manual_restore_required"])

    def test_the_public_outcome_holds_only_bounded_facts(self):
        # The gateway already bounds what it reads; the projection bounds
        # again, so a foreign value is omitted, never copied.
        facts = runtime_module._addon_update_readback_facts(
            {
                "status": "failed",
                "mismatch_fields": ["Not A Code", "x" * 80] + ["ok_code"] * 9,
                "evidence": {
                    "outcome_class": "other_version",
                    "read_back": {
                        "plan_installed": "1.0.0",
                        "plan_latest": "\x1b[2J",
                        "post_installed": "9" * 65,
                        "post_latest": {"nested": "value"},
                    },
                    "pre_update_backup_id": "../../escape",
                    "rollback": MANUAL_RESTORE_TEXT,
                    "token": "synthetic-secret",
                },
            }
        )
        self.assertEqual(facts["mismatch_fields"], ["ok_code"] * 8)
        self.assertEqual(
            facts["versions"],
            {
                "plan_installed": "1.0.0",
                "plan_latest": "[omitted]",
                "post_installed": "[omitted]",
                "post_latest": "[omitted]",
            },
        )
        self.assertEqual(facts["pre_update_backup_id"], "[omitted]")
        self.assertNotIn("synthetic-secret", repr(facts))

    def assert_not_settled(self, service, plan):
        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(persisted.status.value, "failed")
        self.assertNotEqual(persisted.status.value, "applied")

    async def settle(self, service):
        expiry = max(
            datetime.fromisoformat(item.lease_expires_at)
            for item in service.f3_runtime.locks.records()
        )
        self.clock.advance(seconds=(expiry - self.clock()).total_seconds() + 1)
        await service.f3_runtime.recover_once("periodic")

    def assert_verified(self, service, plan, applied):
        task = service.get_execution_task(applied["task_id"])
        self.assertEqual(task["state"], "succeeded_verified", task)

    async def assert_refused_before_dispatch(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)
        self.assertIs(result["provider_dispatch_occurred"], False)

    async def assert_stale_at_preflight(self, service, plan):
        # F3's strategy preflight; test_hamcp809_addon_update_f3 pins its
        # stale_baseline reason.
        await self.assert_refused_before_dispatch(service, plan)

    async def assert_stopped_before_update(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        # F3's coarse state for a confirmed failure; the child proves the
        # update was never applied.
        self.assertEqual(result["task_state"], "failed_post_dispatch", result)
        task = result["execution_task"]
        self.assertEqual(
            [
                child["normalized_outcome"]
                for child in task["verification_summary"]["children"]
            ],
            ["dispatch_failed_confirmed"],
        )
        self.assertEqual(
            task["legacy_projection"]["execution_outcome"], "not_applied"
        )

    async def test_a_failed_backup_never_updates(self):
        for name in ("rejected", "failed_readback"):
            with self.subTest(case=name):
                self.h = Harness()
                self.supervisor = self.h.supervisor
                if name == "rejected":
                    self.h.native.send_failure = NativeOperationalError(
                        "operation_rejected", dispatched=True
                    )
                else:
                    self.h.backups.verdicts = ["failed"]
                service, plan = await self.granted()

                await self.assert_stopped_before_update(service, plan)

                self.assertEqual(self.supervisor.posts, [])

    async def test_a_backup_that_never_settles_never_updates(self):
        self.h.backups.verdicts = ["pending"]
        service, plan = await self.granted()

        await self.assert_stopped_before_update(service, plan)

        self.assertEqual(self.supervisor.posts, [])

    async def test_drift_during_the_backup_sends_no_update(self):
        def move():
            self.supervisor.addons[SLUG]["version_latest"] = "1.2.0"

        self.h.native.on_send = move
        service, plan = await self.granted()

        await self.assert_stopped_before_update(service, plan)

        self.assertEqual(len(self.backups_sent()), 1)
        self.assertEqual(self.supervisor.posts, [])

    async def test_update_and_restart_share_one_addon_lock(self):
        # An update still observing holds ``addon:{slug}``: a restart of the
        # same add-on fails before dispatch.
        self.supervisor.update_installs = False
        self.supervisor.post_failure = None
        service, update = await self.granted()
        restart = await self.grant(
            service,
            await service.create_addon_restart_plan(addon_slug=SLUG),
        )
        self.supervisor.post_failure = sa.TransportFailure(sent=True, timeout=True)
        first = await service.apply(update["plan_id"], update["plan_hash"])
        self.assertEqual(first["task_state"], "observing", first)
        self.supervisor.post_failure = None

        second = await service.apply(restart["plan_id"], restart["plan_hash"])

        self.assertEqual(second["task_state"], "failed_pre_dispatch", second)
        self.assertEqual(self.supervisor.posts, [UPDATE_POST])


# HAMCP-809 (D123b): these native writes are not offered in 2.19.  The
# dormant code stays tested here, with the switch on, for HAMCP-860.
_WRITES_ON = unittest.mock.patch.object(
    service_module, "NATIVE_ADDON_WRITES_OFFERED", True
)


def setUpModule():
    _WRITES_ON.start()


def tearDownModule():
    _WRITES_ON.stop()


if __name__ == "__main__":
    unittest.main()
