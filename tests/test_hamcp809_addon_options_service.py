"""HAMCP-809 (2.19.0 A2 h): governed add-on options writes end to end.

``create_addon_restart_plan(action="set_addon_options", changes=...)`` plans one
write of another add-on's shown options (A1 O3). The plan is externally
approved and applied through the governance service, with and without the F3
runtime: one options POST built from a fresh read, then an exact read-back.
A rollback is its own plan, bound to that read-back (O8). Supervisor is an
in-process fake; every value is synthetic.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from html import escape, unescape
import json
import re
from pathlib import Path
import sys
import unittest
import unittest.mock
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.approval_web import _render_review  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as runtime_module  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    CORE_DEPENDENCY_TEXT,
)
from ha_mcp_engineering.providers import addon_options  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    SELF,
    UPSTREAM_SLUG,
    gateway,
    info,
)
from tests.test_hamcp809_addon_options_gateway import (  # noqa: E402
    CHANGE,
    SECRET,
    SLUG,
    OptionsSupervisor,
    options_record,
)
from tests.test_hamcp809_addon_restart_service import (  # noqa: E402
    _ServiceHarness,
    _with_f3,
)


PLANNING_ROUTES = ["self_info", "info", "options_validate"]
OPTIONS_POST = ("/addons/{}/options", (SLUG,))


class GovernedAddonOptionsTests(_ServiceHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.supervisor = OptionsSupervisor()

    def lifecycle(self, process: str = "synthetic-hamcp809-process"):
        return gateway(self.supervisor, process_instance_id=process)

    async def planned(self, changes=None):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(
            addon_slug=SLUG,
            action="set_addon_options",
            changes=list(CHANGE if changes is None else changes),
        )
        return service, created

    async def granted(self, changes=None):
        service, created = await self.planned(changes)
        return service, await self.grant(service, created)

    def options_posts(self):
        return [
            (request.template, tuple(request.values))
            for request in self.supervisor.requests
            if request.route_key == "options"
        ]

    def stored(self):
        return self.supervisor.addons[SLUG]["options"]

    def assert_no_secret_anywhere(self):
        for path in Path(self.temp.name).rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET, path.read_text(errors="replace"), path)

    async def rendered(self, service, created) -> str:
        plan = created["plan"]
        pending = service.approve(plan["plan_id"], plan["plan_hash"])
        review, csrf = await service.issue_external_csrf(
            plan["plan_id"], pending["challenge_id"]
        )
        return _render_review("", review, csrf)

    LONG = "k" * 70

    def long_record(self):
        record = options_record()
        record["schema"].append({
            "name": self.LONG, "type": "schema", "schema": [
                {"name": self.LONG, "type": "schema", "schema": [
                    {"name": "first_leaf", "type": "boolean"},
                    {"name": "second_leaf", "type": "boolean"},
                    {"name": "nested_key", "type": "string", "format": "password"},
                ]},
            ],
        })
        record["options"][self.LONG] = {self.LONG: {
            "first_leaf": False, "second_leaf": False, "nested_key": SECRET,
        }}
        return record

    # Approval page (A2-R1-03) -------------------------------------------

    async def test_the_approval_page_shows_each_changed_path_and_value(self):
        service, created = await self.planned()
        html = await self.rendered(service, created)
        for text in ('options["log_level"]', '"info"', '"debug"'):
            self.assertIn(f"<td>{escape(text)}</td>", html)
        self.assertNotIn(SECRET, html)

    async def test_a_change_the_page_would_cut_is_refused_before_validation(self):
        self.supervisor = OptionsSupervisor({SLUG: self.long_record()})
        for leaf in ("first_leaf", "second_leaf"):
            path = [self.LONG, self.LONG, leaf]
            with self.subTest(leaf=leaf):
                self.supervisor.requests.clear()
                with self.assertRaises(GovernanceError) as caught:
                    await self.planned([{"path": path, "value": True}])
                self.assertEqual(
                    caught.exception.code, ErrorCode.OPERATIONAL_VALIDATION_FAILED
                )
                self.assertEqual(
                    caught.exception.details["options_refusal"],
                    {"code": "review_too_long", "path": path},
                )
                self.assertNotIn(
                    "options_validate",
                    [request.route_key for request in self.supervisor.requests],
                )
                self.assertEqual(self.options_posts(), [])

    async def test_an_unchanged_name_the_page_would_cut_is_counted(self):
        self.supervisor = OptionsSupervisor({SLUG: self.long_record()})
        service, created = await self.planned()
        rows = created["plan"]["dry_run_results"]["changed_fields"]
        self.assertTrue(all(len(row["field"]) <= 160 for row in rows))
        self.assertNotIn("nested_key", json.dumps(rows))
        self.assertEqual(
            rows[-1],
            {
                "field": "options (not named)",
                "before": "1 more unchanged, values not shown",
                "after": "1 more unchanged, values not shown",
            },
        )
        html = await self.rendered(service, created)
        self.assertIn(escape("1 more unchanged, values not shown"), html)
        self.assertNotIn(SECRET, html)

    # A2-R1-03: distinct changes render distinctly. Each case is a change
    # (path, value) on a record whose booleans and select choices carry the
    # texts; ZW and ZWNJ render as the same replacement mark on the page.
    ZW, ZWNJ = "zone\u200ba", "zone\u200ca"
    BOUNDARY = "\u00e9" * 498  # review text exactly 500 characters
    CHOICES = ["plain", ZW, ZWNJ, "a  b", "a b", "a\nb", "a\\nb", 'a"b',
               "e\u0301", "\u00e9", BOUNDARY, BOUNDARY + "\u00e9"]

    def unicode_record(self):
        record = options_record()
        record["schema"].extend([
            {"name": self.ZW, "type": "boolean"},
            {"name": self.ZWNJ, "type": "boolean"},
            {"name": "zone a", "type": "boolean"},
            {"name": "mode", "type": "select", "options": list(self.CHOICES)},
            {"name": "zone\u200bkey", "type": "string", "format": "password"},
        ])
        record["options"].update({
            self.ZW: False, self.ZWNJ: False, "zone a": False, "mode": "plain",
            "zone\u200bkey": SECRET,
        })
        return record

    @staticmethod
    def displayed_rows(html):
        """Change rows as a browser shows them: unescaped, spaces collapsed."""

        return [
            tuple(re.sub(r"[ \t\n\r\f]+", " ", unescape(cell)) for cell in row)
            for row in re.findall(
                r"<tr><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td></tr>", html, re.S
            )
        ]

    async def test_accepted_changes_render_exactly_and_distinctly(self):
        accepted = [
            [{"path": ["zone a"], "value": True}],
            *([{"path": ["mode"], "value": value}]
              for value in ("a b", "a\nb", "a\\nb", 'a"b', "\u00e9", self.BOUNDARY)),
        ]
        shown = []
        for changes in accepted:
            self.supervisor = OptionsSupervisor({SLUG: self.unicode_record()})
            with self.subTest(changes=changes):
                service, created = await self.planned(changes)
                rows = self.displayed_rows(await self.rendered(service, created))
                change = changes[0]
                path, value = change["path"], change["value"]
                before = self.unicode_record()["options"][path[0]]
                expected = (
                    addon_options.review_field_name(path),
                    addon_options.review_value_text(before),
                    addon_options.review_value_text(value),
                )
                # What the page shows is the review text, character for
                # character, so the hash-bound change is the one displayed.
                self.assertIn(expected, rows)
                self.assertLessEqual(len(expected[2]), 500)
                shown.append(expected)
                self.assertNotIn(SECRET, json.dumps(rows))
                # The unrepresentable withheld name is counted, not named.
                self.assertFalse(any("key" in row[0] for row in rows))
        self.assertEqual(len(set(shown)), len(accepted))

    async def test_a_change_the_page_would_show_like_another_is_refused(self):
        refused = {
            "zero_width_path": ([self.ZW], True),
            "zero_width_non_joiner_path": ([self.ZWNJ], True),
            "zero_width_value": (["mode"], self.ZW),
            "space_run_value": (["mode"], "a  b"),
            "decomposed_value": (["mode"], "e\u0301"),
        }
        for name, (path, value) in refused.items():
            self.supervisor = OptionsSupervisor({SLUG: self.unicode_record()})
            with self.subTest(case=name):
                with self.assertRaises(GovernanceError) as caught:
                    await self.planned([{"path": path, "value": value}])
                self.assertEqual(
                    caught.exception.code, ErrorCode.OPERATIONAL_VALIDATION_FAILED
                )
                self.assertEqual(
                    caught.exception.details["options_refusal"],
                    {"code": "review_unrepresentable", "path": path},
                )
                self.assertEqual(self.validations(), [])
                self.assertEqual(self.options_posts(), [])
        self.supervisor = OptionsSupervisor({SLUG: self.unicode_record()})
        with self.assertRaises(GovernanceError) as caught:
            await self.planned([{"path": ["mode"], "value": self.BOUNDARY + "\u00e9"}])
        self.assertEqual(
            caught.exception.details["options_refusal"]["code"], "review_too_long"
        )
        self.assertEqual(self.validations(), [])

    # Planning -----------------------------------------------------------

    async def test_plan_binds_the_changes_review_and_disclosures(self):
        service, created = await self.planned()
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operation.value, "set_addon_options")
        self.assertEqual(persisted.target_id, SLUG)
        self.assertEqual(persisted.operational.provider, sa.PROVIDER_ID)
        self.assertEqual(
            persisted.operational.provider_capability_evidence,
            sa.provider_evidence("set_addon_options"),
        )
        baseline = persisted.operational.baseline
        self.assertEqual(
            baseline["options_changes"],
            [{"path": ["log_level"], "before": "info", "after": "debug"}],
        )
        self.assertEqual(
            persisted.policy_decision.policy_class.value, "elevated_admin"
        )
        # The action leads the title; every disclosure reaches the review.
        self.assertTrue(persisted.title.startswith("Set add-on options"))
        for text in (*addon_options.DISCLOSURES, CORE_DEPENDENCY_TEXT):
            self.assertIn(text, persisted.warnings)
        self.assertTrue(
            any(
                warning.startswith("Password check result:")
                for warning in persisted.warnings
            )
        )
        rows = {
            row["field"]: row
            for row in created["plan"]["dry_run_results"]["changed_fields"]
        }
        self.assertEqual(
            rows['options["log_level"]'],
            {
                "field": 'options["log_level"]',
                "before": '"info"',
                "after": '"debug"',
            },
        )
        self.assertEqual(
            rows['options["password"]']["after"], "unchanged, value not shown"
        )
        # Planning reads and validates only; it never writes.
        self.assertEqual(self.supervisor.routes, PLANNING_ROUTES)
        self.assertEqual(self.options_posts(), [])
        self.assert_no_secret_anywhere()

    async def test_changes_are_required_and_set_addon_options_only(self):
        service = await self.started(self.lifecycle())
        ack = {
            "installed_version": "1.0.0",
            "latest_version": "1.1.0",
            "version_relation": "newer_available",
        }
        refused = {
            "set_addon_options_without_changes": ("set_addon_options", None, None),
            "set_addon_options_with_ack": ("set_addon_options", CHANGE, ack),
            "restart_with_changes": ("restart", CHANGE, None),
            "start_with_changes": ("start", CHANGE, None),
            "stop_with_changes": ("stop", CHANGE, None),
            "update_with_changes": ("update", CHANGE, ack),
        }
        for name, (action, changes, version_ack) in refused.items():
            with self.subTest(case=name):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=SLUG,
                        action=action,
                        changes=changes,
                        acknowledge_version_relation=version_ack,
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

    async def test_a_local_refusal_never_validates(self):
        # T25: a change the classifier refuses never reaches options/validate.
        service = await self.started(self.lifecycle())
        for name, changes in {
            "empty": [],
            "not_a_list": {"log_level": "debug"},
            "unknown_path": [{"path": ["no_such_option"], "value": 1}],
            "withheld_path": [{"path": ["password"], "value": "x"}],
            "wrong_type": [{"path": ["verbose"], "value": "yes"}],
            "not_a_choice": [{"path": ["log_level"], "value": "trace"}],
        }.items():
            with self.subTest(case=name):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=SLUG, action="set_addon_options", changes=changes
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                )
        # The change set is classified against the fresh read, so these
        # refusals follow the reads but precede any validate or write.
        self.assertNotIn("options_validate", self.supervisor.routes)
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.repository.list(), [])

    async def test_a_candidate_supervisor_refuses_is_never_planned(self):
        self.supervisor.validation = {
            "valid": False,
            "message": f"synthetic invalid {SECRET}",
            "pwned": None,
        }
        service = await self.started(self.lifecycle())
        with self.assertRaises(GovernanceError) as raised:
            await service.create_addon_restart_plan(
                addon_slug=SLUG, action="set_addon_options", changes=CHANGE
            )
        self.assertNotIn(SECRET, json.dumps(raised.exception.details, default=repr))
        self.assertEqual(self.supervisor.routes, PLANNING_ROUTES)
        self.assertEqual(self.repository.list(), [])
        self.assert_no_secret_anywhere()

    async def test_incomplete_options_planning_evidence_is_never_planned(self):
        # The gateway always returns the options, the changes and a known
        # password-check result; evidence without them is an invariant
        # violation, not a plan.
        service = await self.started(self.lifecycle())
        gateway_ = service.lifecycle_gateway
        original = gateway_.planning_evidence
        for name, mutate in {
            "options_missing": lambda baseline: baseline.pop("options"),
            "options_not_a_dict": lambda baseline: baseline.update(options=[]),
            "changes_missing": lambda baseline: baseline.pop("options_changes"),
            "changes_empty": lambda baseline: baseline.update(options_changes=[]),
            "password_check_unknown": lambda baseline: baseline.update(
                password_check="synthetic-unknown"
            ),
        }.items():
            async def malformed(*args, _mutate=mutate, **kwargs):
                evidence = await original(*args, **kwargs)
                _mutate(evidence["baseline"])
                return evidence

            with self.subTest(case=name), mock.patch.object(
                gateway_, "planning_evidence", malformed
            ):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=SLUG, action="set_addon_options", changes=CHANGE
                    )
                self.assertEqual(
                    raised.exception.code, ErrorCode.INTERNAL_INVARIANT_VIOLATION
                )
        self.assertEqual(self.repository.list(), [])
        self.assertEqual(self.options_posts(), [])

    async def test_self_and_upstream_options_are_never_planned(self):
        self.supervisor.addons = {
            SELF.slug: info(SELF.slug),
            UPSTREAM_SLUG: info(UPSTREAM_SLUG),
        }
        service = await self.started(self.lifecycle())
        for target in ("self", SELF.slug, UPSTREAM_SLUG):
            with self.subTest(target=target):
                with self.assertRaises(GovernanceError):
                    await service.create_addon_restart_plan(
                        addon_slug=target, action="set_addon_options", changes=CHANGE
                    )
        self.assertNotIn("options_validate", self.supervisor.routes)
        self.assertEqual(self.options_posts(), [])
        self.assertEqual(self.repository.list(), [])

    # Approval -----------------------------------------------------------

    async def test_apply_needs_an_approval_of_this_exact_plan(self):
        service, created = await self.planned()
        plan = created["plan"]
        with self.assertRaises(GovernanceError):
            await service.apply(plan["plan_id"], plan["plan_hash"])
        with self.assertRaises(GovernanceError) as raised:
            service.approve(plan["plan_id"], "0" * 64)
        self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
        self.assertEqual(self.options_posts(), [])

    async def test_normalization_holds_the_planned_changes(self):
        service, created = await self.planned()
        plan = self.repository.get(created["plan"]["plan_id"])
        service._require_current_normalization(plan)
        baseline = plan.operational.baseline
        exact = sa.provider_evidence("set_addon_options")
        constraints = exact["argument_constraints"]
        variants = {
            "other_after": baseline
            | {
                "options_changes": [
                    {"path": ["log_level"], "before": "info", "after": "warning"}
                ]
            },
            "other_path": baseline
            | {
                "options_changes": [
                    {"path": ["verbose"], "before": "info", "after": "debug"}
                ]
            },
            "no_changes": baseline | {"options_changes": []},
            # The plan hash and the baseline fingerprint bind the changes
            # too, so only this variant (empty changes under both recomputed)
            # reaches the explicit options-changes rule alone.
            "no_changes_rehashed": baseline | {"options_changes": []},
            "changes_missing": {
                key: value
                for key, value in baseline.items()
                if key != "options_changes"
            },
        }
        rehashed = service_module.stable_hash(
            {
                "operation": plan.operation.value,
                "target_type": plan.target_type,
                "target_id": plan.target_id,
                "options_changes": [],
            }
        )
        for name, changed in variants.items():
            with self.subTest(variant=name):
                self.assert_contract_mismatch(
                    service,
                    replace(
                        plan,
                        operational=replace(plan.operational, baseline=changed),
                        **(
                            {
                                "proposed_config_hash": rehashed,
                                "current_state_fingerprint": (
                                    service_module.stable_hash(changed)
                                ),
                            }
                            if name == "no_changes_rehashed"
                            else {}
                        ),
                    ),
                )
        # Only the Supervisor provider may carry an options write.
        self.assert_contract_mismatch(
            service,
            replace(
                plan,
                operational=replace(plan.operational, provider=LEGACY_PROVIDER),
            ),
        )
        for name, evidence in {
            "restart_evidence": sa.provider_evidence("restart"),
            "update_evidence": sa.provider_evidence("update"),
            "action_changed": exact
            | {"argument_constraints": constraints | {"action": "restart"}},
            # The only variant that kills the normalization mutant: an extra
            # argument key on otherwise exact options evidence.
            "extra_key": exact
            | {"argument_constraints": constraints | {"restart": True}},
        }.items():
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

    def assert_contract_mismatch(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            service._require_current_normalization(plan)
        self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
        self.assertEqual(
            raised.exception.details["reason"],
            "operational_plan_contract_mismatch",
        )

    # Apply --------------------------------------------------------------

    async def test_apply_sends_one_write_and_verifies(self):
        service, plan = await self.granted()
        before = list(self.supervisor.routes)

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assert_applied(result)
        self.assertEqual(self.options_posts(), [OPTIONS_POST])
        # The body is the fresh stored record with only the planned value
        # changed: the withheld password goes back unchanged and unshown.
        (body,) = self.supervisor.sent_bodies
        self.assertEqual(
            body["options"],
            {"verbose": False, "log_level": "debug", "password": SECRET},
        )
        self.assertEqual(self.stored()["log_level"], "debug")
        applied_routes = self.supervisor.routes[len(before):]
        self.assertNotIn("options_validate", applied_routes)
        self.assertEqual(applied_routes.count("options"), 1)
        self.assert_verified(service, plan, result)
        await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(self.options_posts(), [OPTIONS_POST])
        self.assert_no_secret_anywhere()

    async def test_changed_options_before_apply_send_nothing(self):
        service, plan = await self.granted()
        before = len(self.supervisor.requests)
        self.supervisor.addons[SLUG]["options"]["verbose"] = True

        await self.assert_stale_at_apply(service, plan)

        self.assertEqual(self.options_posts(), [])
        # The service's own pre-dispatch check refuses on its one fresh
        # read; the gateway's dispatch read is never reached.
        self.assertEqual(self.supervisor.routes[before:], ["info"])
        self.assertIs(self.stored()["verbose"], True)

    async def test_a_changed_withheld_value_before_apply_sends_nothing(self):
        service, plan = await self.granted()
        before = len(self.supervisor.requests)
        self.supervisor.addons[SLUG]["options"]["password"] = "synthetic-other"

        await self.assert_stale_at_apply(service, plan)

        self.assertEqual(self.options_posts(), [])
        self.assertEqual(self.supervisor.routes[before:], ["info"])

    async def test_a_supervisor_refusal_is_not_applied(self):
        service, plan = await self.granted()
        self.supervisor.options_reply = (
            400,
            json.dumps(
                {"result": "error", "message": f"synthetic {SECRET}"}
            ).encode(),
        )

        await self.assert_refused_after_send(service, plan)

        self.assertEqual(self.options_posts(), [OPTIONS_POST])
        self.assertEqual(self.stored()["log_level"], "info")
        self.assert_no_secret_anywhere()

    async def test_options_and_restart_share_one_addon_lock(self):
        service, options = await self.granted()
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
                self.repository.get(options["plan_id"])
            ),
        )
        async with service._target_locks.setdefault(key, asyncio.Lock()):
            with self.assertRaises(GovernanceError) as raised:
                await service.apply(options["plan_id"], options["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.CHANGE_IN_PROGRESS)
        self.assertEqual(self.options_posts(), [])

    # Rollback (O8) ------------------------------------------------------

    async def test_rollback_is_a_new_approved_plan_that_returns_the_value(self):
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(self.stored()["log_level"], "debug")

        created = await self.rollback(service, plan)

        self.assertEqual(created["status"], "rollback_plan_created")
        self.assertIs(created["approval_required"], True)
        reverse = self.repository.get(created["rollback_plan_id"])
        self.assertEqual(reverse.operation.value, "set_addon_options")
        self.assertEqual(
            reverse.operational.baseline["options_changes"],
            [{"path": ["log_level"], "before": "debug", "after": "info"}],
        )
        # Creating the reverse plan writes nothing.
        self.assertEqual(self.options_posts(), [OPTIONS_POST])
        granted = await self.grant(
            service,
            {
                "plan": {
                    "plan_id": created["rollback_plan_id"],
                    "plan_hash": created["plan_hash"],
                }
            },
        )
        result = await service.apply(granted["plan_id"], granted["plan_hash"])

        self.assert_applied(result)
        self.assertEqual(self.options_posts(), [OPTIONS_POST, OPTIONS_POST])
        self.assertEqual(
            self.stored(),
            {"verbose": False, "log_level": "info", "password": SECRET},
        )
        self.assert_no_secret_anywhere()

    def validations(self):
        return [r for r in self.supervisor.requests if r.route_key == "options_validate"]

    async def test_rollback_refuses_after_the_options_moved(self):
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        self.supervisor.addons[SLUG]["options"]["verbose"] = True
        validated = len(self.validations())

        with self.assertRaises(GovernanceError) as raised:
            await self.rollback(service, plan)

        # A2-R1-07: the binding is checked before the planning validate, so
        # a stale reverse plan sends no validate and no password check (O14).
        self.assertEqual(len(self.validations()), validated)

        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)
        self.assertEqual(
            raised.exception.details["reason_code"], "rollback_baseline_drift"
        )
        self.assertEqual(self.options_posts(), [OPTIONS_POST])

    async def test_a_refused_write_offers_no_rollback(self):
        service, plan = await self.granted()
        self.supervisor.options_reply = (
            400,
            json.dumps({"result": "error", "message": "synthetic"}).encode(),
        )
        await self.assert_refused_after_send(service, plan)

        with self.assertRaises(GovernanceError) as raised:
            await self.rollback(service, plan)

        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)
        self.assertEqual(self.options_posts(), [OPTIONS_POST])

    async def test_a_dispatch_block_descriptor_needs_an_ok_outcome(self):
        # Outside F3 the reverse plan reads the descriptor from the source
        # plan's verification evidence, and only after an ``ok`` write.
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        persisted = self.repository.get(plan["plan_id"])
        for outcome in ("definitive", "ambiguous", None):
            crafted = replace(
                persisted,
                operational=replace(
                    persisted.operational,
                    dispatch={
                        **persisted.operational.dispatch,
                        "options_outcome": outcome,
                    },
                ),
            )
            with self.subTest(outcome=outcome):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_options_rollback_plan(crafted)
                self.assertEqual(
                    raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE
                )
        self.assertEqual(len(self.repository.list()), 1)
        self.assertEqual(self.options_posts(), [OPTIONS_POST])

    async def test_a_dispatch_block_rollback_in_a_new_process_is_refused(self):
        # The descriptor's digests are keyed per process: a new process
        # names the restart instead of comparing them.
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        restarted = await self.started(self.lifecycle("synthetic-process-two"))
        validated = len(self.validations())

        with self.assertRaises(GovernanceError) as raised:
            await restarted.create_addon_options_rollback_plan(
                self.repository.get(plan["plan_id"])
            )

        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)
        self.assertEqual(raised.exception.details["reason_code"], "process_restarted")
        self.assertEqual(len(self.validations()), validated)
        self.assertEqual(self.options_posts(), [OPTIONS_POST])

    async def rollback(self, service, plan):
        # Outside F3, ``rollback_change`` refuses every contract-2 plan, so
        # the dispatch-block branch is reachable only by this direct call.
        return await service.create_addon_options_rollback_plan(
            self.repository.get(plan["plan_id"])
        )

    async def test_rollback_change_refuses_without_f3(self):
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        with self.assertRaises(GovernanceError) as raised:
            await service.rollback_change(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)

    # Outcome hooks ------------------------------------------------------

    def assert_applied(self, result):
        self.assertEqual(result["status"], "applied", result)

    def assert_verified(self, service, plan, result):
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.status.value, "applied")
        self.assertEqual(persisted.operational.verification.status, "verified")
        self.assertEqual(persisted.operational.dispatch["options_outcome"], "ok")

    async def assert_stale_at_apply(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertIs(raised.exception.details["provider_dispatch_occurred"], False)

    async def assert_refused_after_send(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(
            raised.exception.code, ErrorCode.OPERATIONAL_VERIFICATION_FAILED
        )
        self.assertIs(raised.exception.details["provider_dispatch_occurred"], True)
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.status.value, "verification_failed")
        self.assertEqual(
            persisted.operational.dispatch["options_outcome"], "definitive"
        )


class VanishingSupervisor(OptionsSupervisor):
    """Hides the add-on right after an options POST, once armed."""

    vanish = False
    hidden: dict | None = None

    async def __call__(self, request):
        result = await super().__call__(request)
        if self.vanish and request.route_key == "options":
            self.hidden = self.addons.pop(SLUG)
        return result


class PartialSupervisor(OptionsSupervisor):
    """Answers an options POST ok but keeps ``verbose`` as it was."""

    async def __call__(self, request):
        result = await super().__call__(request)
        if request.route_key == "options":
            self.addons[SLUG]["options"]["verbose"] = False
        return result


class F3AddonOptionsTests(GovernedAddonOptionsTests):
    """The same options plans through the F3 runtime."""

    def service(self, lifecycle):
        return _with_f3(self, super().service(lifecycle), lifecycle)

    def assert_applied(self, result):
        self.assertEqual(result["task_state"], "succeeded_verified", result)

    def assert_verified(self, service, plan, result):
        task = service.get_execution_task(result["task_id"])
        self.assertEqual(task["state"], "succeeded_verified", task)

    async def assert_stale_at_apply(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)
        self.assertIs(result["provider_dispatch_occurred"], False)

    async def assert_refused_after_send(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_post_dispatch", result)
        task = result["execution_task"]
        self.assertEqual(
            task["legacy_projection"]["execution_outcome"], "not_applied"
        )
        outcome = self.public_outcome(service, result)
        self.assertEqual(outcome["dispatch"]["outcome"], "definitive")
        self.assertEqual(outcome["readback"]["outcome_class"], "not_applied")
        self.assertEqual(
            outcome["readback"]["mismatch_fields"], ["supervisor_refused"]
        )

    def public_outcome(self, service, result):
        """The child's outcome from get_execution_task alone."""

        task = service.get_execution_task(result["task_id"])
        (child,) = task["f3_children"]
        self.assertNotIn(SECRET, json.dumps(task, default=repr))
        return child["operational_outcome"]

    async def test_a_partly_applied_write_names_its_paths_publicly(self):
        # A2-R1-05: an ok POST whose read-back kept one planned change.
        self.supervisor = PartialSupervisor()
        service, plan = await self.granted(
            CHANGE + [{"path": ["verbose"], "value": True}]
        )

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertNotEqual(result["task_state"], "succeeded_verified", result)
        outcome = self.public_outcome(service, result)
        self.assertEqual(outcome["operation"], "set_addon_options")
        self.assertEqual(outcome["dispatch"]["outcome"], "ok")
        readback = outcome["readback"]
        self.assertEqual(readback["status"], "failed")
        self.assertEqual(readback["outcome_class"], "readback_mismatch")
        self.assertEqual(
            readback["mismatch_fields"], ["options_readback_mismatch"]
        )
        self.assertEqual(
            readback["options_mismatch"],
            {
                "named": [{"field": 'options["verbose"]', "kind": "shown"}],
                "named_overflow": 0,
                "unnamed_count_delta": {},
                "withheld_digest_changed": False,
            },
        )
        self.assertNotIn("expected", json.dumps(readback))

    async def test_an_ambiguous_write_is_public_and_unknown(self):
        self.supervisor.options_failure = sa.TransportFailure(
            sent=True, timeout=True
        )
        service, plan = await self.granted()

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        outcome = self.public_outcome(service, result)
        self.assertEqual(outcome["dispatch"]["outcome"], "ambiguous")
        self.assertIs(outcome["dispatch"]["provider_response_received"], False)
        readback = outcome["readback"]
        self.assertEqual(readback["outcome_class"], "unknown_state")
        self.assertEqual(
            readback["mismatch_fields"], ["dispatch_outcome_unknown"]
        )
        self.assertEqual(
            readback["ambiguous_read_back"],
            {
                "read_back_matches_sent_body": False,
                "read_back_matches_prior_options": True,
            },
        )

    def test_a_withheld_or_unnameable_path_is_counted_not_copied(self):
        facts = runtime_module._addon_options_mismatch_facts(
            {
                "named": [
                    {
                        "path": ["password"],
                        "planned_state": "set",
                        "observed_state": "changed",
                        "kind": "withheld",
                        "value": SECRET,
                    },
                    {"path": ["k" * 200], "kind": "shown", "expected": SECRET},
                    {"path": "not-a-list", "kind": "shown"},
                    {"path": ["ok"], "kind": "other"},
                ],
                "named_overflow": 3,
                "unnamed_count_delta": {"opaque": 1, "Bad Code": 2},
                "withheld_digest_changed": True,
            }
        )
        self.assertEqual(
            facts["named"],
            [
                {
                    "field": 'options["password"]',
                    "kind": "withheld",
                    "planned_state": "set",
                    "observed_state": "changed",
                }
            ],
        )
        self.assertEqual(facts["named_overflow"], 6)
        self.assertEqual(facts["unnamed_count_delta"], {"opaque": 1})
        self.assertNotIn(SECRET, repr(facts))

    async def rollback(self, service, plan):
        return await service.rollback_change(plan["plan_id"], plan["plan_hash"])

    async def test_rollback_change_refuses_without_f3(self):
        """Not applicable: this class runs with F3."""

    async def test_a_dispatch_block_descriptor_needs_an_ok_outcome(self):
        """Not applicable: F3 never writes the dispatch block (below)."""

    async def test_a_dispatch_block_rollback_in_a_new_process_is_refused(self):
        """Not applicable: under F3 see the process-restart test below."""

    async def test_options_and_restart_share_one_addon_lock(self):
        # An options write still observing holds ``addon:{slug}``: a restart
        # of the same add-on fails before dispatch. The add-on is unreadable
        # right after the write, so its read-back stays pending.
        self.supervisor = VanishingSupervisor()
        service, options = await self.granted()
        restart = await self.grant(
            service,
            await service.create_addon_restart_plan(addon_slug=SLUG),
        )
        self.supervisor.vanish = True
        first = await service.apply(options["plan_id"], options["plan_hash"])
        self.assertEqual(first["task_state"], "observing", first)
        self.supervisor.addons[SLUG] = self.supervisor.hidden

        second = await service.apply(restart["plan_id"], restart["plan_hash"])

        self.assertEqual(second["task_state"], "failed_pre_dispatch", second)
        self.assertEqual(self.options_posts(), [OPTIONS_POST])
        self.assertEqual(self.supervisor.posts.count(("/addons/{}/restart", (SLUG,))), 0)

    async def test_the_dispatch_block_branch_is_unused_under_f3(self):
        # F3 never writes the source plan's dispatch block, so a direct call
        # without the in-process descriptor finds nothing to reverse.
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        with self.assertRaises(GovernanceError) as raised:
            await service.create_addon_options_rollback_plan(
                self.repository.get(plan["plan_id"])
            )
        self.assertEqual(
            raised.exception.details["reason_code"],
            "addon_options_rollback_not_prepared",
        )

    async def test_public_rollback_availability_follows_this_process(self):
        # A2-R1-05: the stored fact is history (a descriptor was prepared);
        # availability is current and needs the descriptor still held here.
        service, plan = await self.granted()
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        readback = self.public_outcome(service, result)["readback"]
        self.assertIs(readback["rollback_descriptor_prepared"], True)
        self.assertIs(readback["rollback_available"], True)

        restarted = await self.started(self.lifecycle("synthetic-process-two"))
        readback = self.public_outcome(restarted, result)["readback"]
        self.assertIs(readback["rollback_descriptor_prepared"], True)
        self.assertIs(readback["rollback_available"], False)
        with self.assertRaises(GovernanceError) as raised:
            await restarted.rollback_change(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)

        # The original process still holds it: the approved reverse plan
        # remains available there.
        self.assertIs(
            self.public_outcome(service, result)["readback"]["rollback_available"],
            True,
        )
        created = await self.rollback(service, plan)
        self.assertEqual(created["status"], "rollback_plan_created")

    async def test_an_evicted_descriptor_is_not_available(self):
        service, plan = await self.granted()
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        strategy = service.f3_runtime.operational_adapter._strategy(
            "set_addon_options"
        )
        # The strategy's own bound; no explicit f3 import (packaging boundary).
        bound = sys.modules[type(strategy).__module__].MAX_OPTIONS_PROCESS_ENTRIES
        for index in range(bound):
            strategy._remember(
                strategy._rollback, f"synthetic-other-plan-{index}", {}
            )

        readback = self.public_outcome(service, result)["readback"]

        self.assertIs(readback["rollback_descriptor_prepared"], True)
        self.assertIs(readback["rollback_available"], False)
        with self.assertRaises(GovernanceError) as raised:
            await self.rollback(service, plan)
        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)

    async def test_a_refused_write_prepares_no_rollback(self):
        service, plan = await self.granted()
        self.supervisor.options_reply = (
            400,
            json.dumps({"result": "error", "message": "synthetic"}).encode(),
        )
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        readback = self.public_outcome(service, result)["readback"]
        self.assertIs(readback["rollback_descriptor_prepared"], False)
        self.assertIs(readback["rollback_available"], False)

    async def test_a_malformed_stored_outcome_is_omitted_not_a_fault(self):
        # A2-R2-01: a corrupt sidecar never faults task projection; the
        # task and its child remain readable.
        service, plan = await self.granted()
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        store = service.f3_runtime.addon_outcomes
        (path,) = store.root.glob("*.json")
        value = json.loads(path.read_text(encoding="utf-8"))
        value["operation"] = ["set_addon_options"]
        body = {k: v for k, v in value.items() if k != "record_hash"}
        value["record_hash"] = runtime_module.stable_hash(body)
        path.write_text(json.dumps(value), encoding="utf-8")

        task = service.get_execution_task(result["task_id"])

        self.assertEqual(task["state"], "succeeded_verified", task)
        (child,) = task["f3_children"]
        self.assertIsNone(child["operational_outcome"])
        self.assertEqual(service.f3_runtime._readiness_faults, {})

    async def test_rollback_after_a_process_restart_is_refused(self):
        # The descriptor lives in this process only (disclosed): a new
        # process has none, and the digests it bound are keyed per process.
        service, plan = await self.granted()
        await service.apply(plan["plan_id"], plan["plan_hash"])
        restarted = await self.started(self.lifecycle("synthetic-process-two"))

        with self.assertRaises(GovernanceError) as raised:
            await restarted.rollback_change(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(raised.exception.code, ErrorCode.ROLLBACK_NOT_AVAILABLE)
        self.assertEqual(
            raised.exception.details["reason_code"],
            "addon_options_rollback_not_prepared",
        )
        self.assertEqual(self.options_posts(), [OPTIONS_POST])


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
