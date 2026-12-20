"""HAMCP-809 (A2 g, h): ``set_addon_options`` through the lifecycle gateway.

Synthetic Supervisor fixtures only: the client runs over an in-process fake
transport that records every request and never touches a network. The
synthetic password value must never reach a baseline, a refusal or any
verification evidence.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
    options_state_matches,
)
from ha_mcp_engineering.providers import addon_options  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    SELF,
    UPSTREAM_SLUG,
    FakeSupervisor,
    gateway,
    ok,
    run,
)


SLUG = "local_synthetic_player"
SECRET = "synthetic-hamcp809-options-secret"
SCHEMA = [
    {"name": "verbose", "type": "boolean"},
    {"name": "log_level", "type": "select", "options": ["debug", "info", "warning"]},
    {"name": "password", "type": "string", "format": "password"},
]
CHANGE = [{"path": ["log_level"], "value": "debug"}]


def options_record(slug: str = SLUG, *, version: str = "1.0.0", **options) -> dict:
    values = {"verbose": False, "log_level": "info", "password": SECRET}
    values.update(options)
    return {
        "slug": slug,
        "name": f"Synthetic {slug}",
        "description": "Synthetic add-on",
        "repository": "local",
        "state": "started",
        "version": version,
        "version_latest": version,
        "update_available": False,
        "options": values,
        "schema": copy.deepcopy(SCHEMA),
    }


class OptionsSupervisor(FakeSupervisor):
    """Adds the role read, ``options/validate`` and a storing options POST.

    ``after_info`` runs after each ``info`` read with the count so far, so a
    test can change the stored record between S1 and S2.
    """

    def __init__(self, addons=None, *, role: str = "manager") -> None:
        super().__init__(addons or {SLUG: options_record()})
        self.self_record = {
            "slug": SELF.slug,
            "name": SELF.name,
            "repository": SELF.repository,
            "state": "started",
            "version": SELF.version,
            "version_latest": SELF.version,
            "hassio_role": role,
        }
        self.validation: dict = {"valid": True, "pwned": None}
        self.options_reply: tuple[int, bytes] | None = None
        self.options_failure: Exception | None = None
        self.info_reads = 0
        self.after_info = None
        self.sent_bodies: list[dict] = []

    async def __call__(self, request):
        if request.route_key == "options_validate":
            self.requests.append(request)
            self.events.append(f"{request.method}:{request.template}")
            return 200, ok(self.validation)
        if request.route_key == "options":
            self.requests.append(request)
            self.events.append(f"{request.method}:{request.template}")
            self.sent_bodies.append(copy.deepcopy(dict(request.body)))
            if self.options_failure is not None:
                raise self.options_failure
            if self.options_reply is not None:
                return self.options_reply
            self.addons[request.values[0]]["options"] = copy.deepcopy(
                request.body["options"]
            )
            return 200, ok({})
        result = await super().__call__(request)
        if request.route_key == "info":
            self.info_reads += 1
            if self.after_info is not None:
                self.after_info(self.info_reads)
        return result

    @property
    def routes(self) -> list[str]:
        return [request.route_key for request in self.requests]


def assert_no_secret(test: unittest.TestCase, value) -> None:
    test.assertNotIn(SECRET, json.dumps(value, default=repr))
    test.assertNotIn(SECRET, repr(value))


def plan(supervisor: OptionsSupervisor, changes=None, **kwargs) -> dict:
    return run(
        gateway(supervisor, **kwargs).planning_evidence(
            "set_addon_options", SLUG, changes=CHANGE if changes is None else changes
        )
    )


def refusal(test, coro) -> LifecycleGatewayError:
    with test.assertRaises(LifecycleGatewayError) as caught:
        run(coro)
    assert_no_secret(test, caught.exception.category)
    assert_no_secret(test, caught.exception.detail)
    return caught.exception


class OptionsPlanningTests(unittest.TestCase):
    def test_new_plan_binds_state_changes_and_disclosures_without_values(self):
        supervisor = OptionsSupervisor()
        evidence = plan(supervisor)
        self.assertEqual(evidence["provider"], sa.provider_evidence("set_addon_options"))
        baseline = evidence["baseline"]
        self.assertEqual(
            baseline["options_changes"],
            [{"path": ["log_level"], "before": "info", "after": "debug"}],
        )
        self.assertEqual(baseline["target_class"], "other_addon")
        self.assertEqual(baseline["addon"]["slug"], SLUG)
        self.assertEqual(
            baseline["options"]["classifier_version"],
            addon_options.CLASSIFIER_VERSION,
        )
        self.assertEqual(baseline["options"]["installed_version"], "1.0.0")
        self.assertEqual(baseline["disclosures"], list(addon_options.DISCLOSURES))
        self.assertIn("password_check", baseline)
        withheld_paths = [
            entry["path"]
            for entry in baseline["options"]["withheld_state_map"]["named"]
        ]
        self.assertIn(["password"], withheld_paths)
        assert_no_secret(self, evidence)
        # One role read, one options read, one validate; no options POST.
        self.assertEqual(supervisor.routes, ["self_info", "info", "options_validate"])
        validate = supervisor.requests[-1]
        self.assertEqual(validate.body["log_level"], "debug")
        self.assertEqual(validate.body["password"], SECRET)

    def test_preflight_rereads_state_only(self):
        supervisor = OptionsSupervisor()
        evidence = run(
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, provider=sa.PROVIDER_ID
            )
        )
        self.assertNotIn("options_changes", evidence["baseline"])
        self.assertEqual(supervisor.routes, ["info"])
        planned = plan(OptionsSupervisor())["baseline"]["options"]
        self.assertTrue(
            options_state_matches(planned, evidence["baseline"]["options"])
        )
        assert_no_secret(self, evidence)

    def test_preflight_with_changes_and_new_plan_without_changes_refuse(self):
        supervisor = OptionsSupervisor()
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, provider=sa.PROVIDER_ID, changes=CHANGE
            ),
        )
        self.assertEqual(error.category, "invalid_request")
        error = refusal(
            self, gateway(supervisor).planning_evidence("set_addon_options", SLUG)
        )
        self.assertEqual(error.category, "invalid_request")
        self.assertEqual(supervisor.requests, [])

    def test_changes_on_another_operation_refuse(self):
        supervisor = OptionsSupervisor()
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "restart_addon", SLUG, changes=CHANGE
            ),
        )
        self.assertEqual(error.category, "invalid_request")
        self.assertEqual(supervisor.requests, [])

    def test_self_upstream_and_withheld_targets_refuse_before_any_read(self):
        cases = (
            ("self", "self_target_refused"),
            (SELF.slug, "self_target_refused"),
            (UPSTREAM_SLUG, "upstream_addon_identity_unavailable"),
            ("abcd5678_ha_mcp", "options_target_withheld"),
        )
        for target, code in cases:
            with self.subTest(target=target):
                supervisor = OptionsSupervisor()
                error = refusal(
                    self,
                    gateway(supervisor).planning_evidence(
                        "set_addon_options", target, changes=CHANGE
                    ),
                )
                self.assertEqual(error.category, code)
                self.assertEqual(supervisor.requests, [])

    def test_wrong_provider_refuses(self):
        supervisor = OptionsSupervisor()
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, provider="upstream_operational_lifecycle"
            ),
        )
        self.assertEqual(error.category, "provider_identity_mismatch")
        self.assertEqual(supervisor.requests, [])

    def test_role_without_full_options_read_refuses_before_options_read(self):
        for role in ("default", "homeassistant", "backup", None):
            with self.subTest(role=role):
                supervisor = OptionsSupervisor(role=role)
                error = refusal(
                    self,
                    gateway(supervisor).planning_evidence(
                        "set_addon_options", SLUG, changes=CHANGE
                    ),
                )
                self.assertEqual(error.category, "capability_unavailable")
                self.assertEqual(supervisor.routes, ["self_info"])

    def test_plan_change_refusals_name_only_allowed_paths(self):
        cases = (
            ([{"path": ["password"], "value": "other"}], "path_withheld"),
            ([{"path": ["missing"], "value": True}], "not_in_schema"),
            ([{"path": ["log_level"], "value": "info"}], "no_change"),
            ([], "changes_empty"),
            ([{"path": ["log_level"], "value": "debug", "x": 1}], "changes_invalid"),
        )
        for changes, code in cases:
            with self.subTest(code=code):
                supervisor = OptionsSupervisor()
                error = refusal(
                    self,
                    gateway(supervisor).planning_evidence(
                        "set_addon_options", SLUG, changes=changes
                    ),
                )
                self.assertEqual(error.category, code)
                self.assertEqual(error.detail["code"], code)
                self.assertNotIn("options_validate", supervisor.routes)
                self.assertNotIn("options", supervisor.routes)

    def test_bounds_refusal_comes_from_the_read(self):
        supervisor = OptionsSupervisor(
            {SLUG: options_record(**{f"k{i}": i for i in range(250)})}
        )
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, changes=CHANGE
            ),
        )
        self.assertEqual(error.category, "options_bounds_exceeded")
        self.assertNotIn("options_validate", supervisor.routes)

    def test_supervisor_invalid_candidate_refuses_with_paths_only(self):
        supervisor = OptionsSupervisor()
        supervisor.validation = {"valid": False, "pwned": True}
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, changes=CHANGE
            ),
        )
        self.assertEqual(error.category, "supervisor_validation_failed")
        self.assertEqual(error.detail["changed_paths"], [["log_level"]])
        self.assertIn("password_check", error.detail)
        self.assertNotIn("options", supervisor.routes)

    def test_unreadable_options_record_refuses(self):
        supervisor = OptionsSupervisor()
        supervisor.addons[SLUG]["options"] = ["not", "a", "dict"]
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, changes=CHANGE
            ),
        )
        self.assertEqual(error.category, "supervisor_response_invalid")

    def test_lookalike_self_record_refuses(self):
        supervisor = OptionsSupervisor()
        supervisor.addons[SLUG]["name"] = SELF.name
        supervisor.addons[SLUG]["repository"] = SELF.repository
        supervisor.addons[SLUG]["version"] = SELF.version
        error = refusal(
            self,
            gateway(supervisor).planning_evidence(
                "set_addon_options", SLUG, changes=CHANGE
            ),
        )
        self.assertEqual(error.category, "self_addon_identity_unavailable")


def planned_baseline() -> dict:
    return plan(OptionsSupervisor())["baseline"]


async def no_hook():
    return None


class OptionsDispatchTests(unittest.TestCase):
    def dispatch(self, supervisor, baseline, *, hook=None, **kwargs):
        calls: list[str] = []

        def before():
            calls.append("before")

        result = run(
            gateway(supervisor, **kwargs).dispatch_addon_options(
                SLUG,
                baseline=baseline,
                before_dispatch=hook or before,
                provider=sa.PROVIDER_ID,
            )
        )
        return result, calls

    def test_ok_sends_one_body_from_fresh_state_with_only_planned_values(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()
        result, calls = self.dispatch(supervisor, baseline)
        self.assertEqual(result.outcome, "ok")
        self.assertEqual(calls, ["before"])
        self.assertEqual(supervisor.routes, ["info", "info", "options"])
        self.assertEqual(
            supervisor.sent_bodies,
            [{"options": {"verbose": False, "log_level": "debug", "password": SECRET}}],
        )
        self.assertEqual(result.response["provider_operation"], "supervisor_rest_addon_set_addon_options")
        self.assertEqual(result.binding["process_instance_id"], "synthetic-hamcp809-process")
        assert_no_secret(self, result.response)
        assert_no_secret(self, result.binding)

    def test_changed_state_before_s1_is_stale_and_sends_nothing(self):
        baseline = planned_baseline()
        for change in (
            {"verbose": True},
            {"password": "synthetic-hamcp809-options-other"},
        ):
            with self.subTest(change=sorted(change)):
                supervisor = OptionsSupervisor({SLUG: options_record(**change)})
                error = refusal(
                    self,
                    gateway(supervisor).dispatch_addon_options(
                        SLUG,
                        baseline=baseline,
                        before_dispatch=no_hook,
                        provider=sa.PROVIDER_ID,
                    ),
                )
                self.assertEqual(error.category, "stale_state")
                self.assertEqual(supervisor.routes, ["info"])

    def test_changed_version_before_s1_is_stale(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor({SLUG: options_record(version="1.0.1")})
        error = refusal(
            self,
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=no_hook, provider=sa.PROVIDER_ID
            ),
        )
        self.assertEqual(error.category, "stale_state")

    def test_change_between_s1_and_s2_is_stale_and_sends_nothing(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()

        def change_withheld(count):
            if count == 1:
                supervisor.addons[SLUG]["options"]["password"] = "synthetic-other"

        supervisor.after_info = change_withheld
        error = refusal(
            self,
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=no_hook, provider=sa.PROVIDER_ID
            ),
        )
        self.assertEqual(error.category, "stale_state")
        self.assertEqual(supervisor.routes, ["info", "info"])

    def test_body_that_would_drop_a_key_refuses_before_send(self):
        # Planning refuses such a record; this baseline is the preflight
        # state plus a planned change, so only the dispatch guard stands.
        record = options_record(legacy_flag=True)
        state = run(
            gateway(OptionsSupervisor({SLUG: copy.deepcopy(record)})).planning_evidence(
                "set_addon_options", SLUG, provider=sa.PROVIDER_ID
            )
        )["baseline"]
        baseline = dict(
            state,
            options_changes=[{"path": ["log_level"], "before": "info", "after": "debug"}],
        )
        supervisor = OptionsSupervisor({SLUG: record})
        error = refusal(
            self,
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=no_hook, provider=sa.PROVIDER_ID
            ),
        )
        self.assertEqual(error.category, "would_drop_keys")
        self.assertEqual(error.detail, {"code": "would_drop_keys", "count": 1})
        self.assertEqual(supervisor.routes, ["info"])

    def test_wrong_provider_and_malformed_changes_refuse_before_any_read(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()
        error = refusal(
            self,
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=no_hook, provider=None
            ),
        )
        self.assertEqual(error.category, "provider_identity_mismatch")
        for bad in (None, [], [{"path": "log_level", "before": "a", "after": "b"}],
                    [{"path": ["log_level"], "after": "b"}]):
            with self.subTest(bad=bad):
                broken = dict(baseline, options_changes=bad)
                error = refusal(
                    self,
                    gateway(supervisor).dispatch_addon_options(
                        SLUG, baseline=broken, before_dispatch=no_hook,
                        provider=sa.PROVIDER_ID,
                    ),
                )
                self.assertEqual(error.category, "invalid_request")
        self.assertEqual(supervisor.requests, [])

    def test_a_precheck_refusal_is_not_dispatched(self):
        # A1-02: the transport's own refusal comes before the intent hook.
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()
        supervisor.precheck_failure = sa.SupervisorAddonError("permission_failure")
        hooks = []

        async def hook():
            hooks.append(1)

        error = refusal(
            self,
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=hook, provider=sa.PROVIDER_ID
            ),
        )
        # The gateway's existing category for a Supervisor permission refusal.
        self.assertEqual(error.category, "capability_unavailable")
        self.assertFalse(error.dispatched)
        self.assertEqual((hooks, supervisor.sent_bodies), ([], []))

    def test_an_unconnected_failure_past_the_boundary_is_ambiguous(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()
        supervisor.options_failure = sa.TransportFailure(sent=False)
        result, _calls = self.dispatch(supervisor, baseline)
        self.assertEqual(result.outcome, "ambiguous")
        self.assertEqual(result.response["code"], "indeterminate_dispatch")
        self.assertEqual(len(supervisor.sent_bodies), 1)

    def test_hook_failure_sends_nothing(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()

        def boom():
            raise RuntimeError("synthetic hook failure")

        with self.assertRaises(RuntimeError):
            self.dispatch(supervisor, baseline, hook=boom)
        self.assertNotIn("options", supervisor.routes)

    def test_supervisor_refusal_is_definitive(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()
        supervisor.options_reply = (
            400,
            json.dumps({"result": "error", "message": SECRET}).encode(),
        )
        result, calls = self.dispatch(supervisor, baseline)
        self.assertEqual(result.outcome, "definitive")
        self.assertTrue(result.provider_response_received)
        self.assertEqual(result.response["status"], 400)
        assert_no_secret(self, result.response)

    def test_lost_answer_is_ambiguous(self):
        baseline = planned_baseline()
        for failure, reply in (
            (sa.TransportFailure(sent=True), None),
            (None, (502, b"")),
            (None, (500, json.dumps({"result": "error", "message": "x"}).encode())),
        ):
            with self.subTest(reply=reply):
                supervisor = OptionsSupervisor()
                supervisor.options_failure = failure
                supervisor.options_reply = reply
                result, _calls = self.dispatch(supervisor, baseline)
                self.assertEqual(result.outcome, "ambiguous")
                self.assertEqual(result.response["code"], "indeterminate_dispatch")
                self.assertEqual(len(supervisor.sent_bodies), 1)


def applied(*, process="synthetic-hamcp809-process"):
    baseline = planned_baseline()
    supervisor = OptionsSupervisor()
    result = run(
        gateway(supervisor, process_instance_id=process).dispatch_addon_options(
            SLUG, baseline=baseline, before_dispatch=no_hook, provider=sa.PROVIDER_ID
        )
    )
    return baseline, supervisor, result


def verify(supervisor, baseline, outcome, binding, **kwargs) -> dict:
    return run(
        gateway(supervisor, **kwargs).verify_addon_options(
            SLUG, baseline=baseline, outcome=outcome, binding=binding
        )
    )


class OptionsVerificationTests(unittest.TestCase):
    def test_applied_read_back_verifies_with_rollback_descriptor(self):
        baseline, supervisor, result = applied()
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        self.assertEqual(outcome["status"], "verified")
        self.assertEqual(outcome["mismatch_fields"], [])
        evidence = outcome["evidence"]
        self.assertEqual(evidence["outcome_class"], "applied")
        self.assertFalse(evidence["redispatch_performed"])
        descriptor = evidence["rollback_descriptor"]
        self.assertEqual(descriptor["kind"], "addon_options_rollback")
        self.assertFalse(descriptor["validated"])
        self.assertEqual(descriptor["changes"], [{"path": ["log_level"], "value": "info"}])
        self.assertEqual(evidence["rollback_note"], addon_options.ROLLBACK_SPLIT_TEXT)
        assert_no_secret(self, outcome)
        self.assertNotIn("options", supervisor.routes[3:])

    def test_other_value_read_back_is_a_mismatch_without_values(self):
        baseline, supervisor, result = applied()
        supervisor.addons[SLUG]["options"]["log_level"] = "warning"
        supervisor.addons[SLUG]["options"]["password"] = "synthetic-hamcp809-other"
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["mismatch_fields"], ["options_readback_mismatch"])
        # The shown path names both values; the withheld password only says
        # that something withheld changed.
        self.assertEqual(
            outcome["evidence"]["mismatch"],
            {
                "named": [{
                    "path": ["log_level"], "expected": "debug",
                    "observed": "warning", "kind": "shown",
                }],
                "named_overflow": 0,
                "unnamed_count_delta": {},
                "withheld_digest_changed": True,
            },
        )
        assert_no_secret(self, outcome)
        self.assertNotIn("synthetic-hamcp809-other", json.dumps(outcome))
        # The changed path no longer holds the planned value: no descriptor.
        self.assertIsNone(outcome["evidence"]["rollback_descriptor"])

    def test_rollback_descriptor_absent_unless_befores_restore_s2_exactly(self):
        cases = (
            ("withheld value changed", {"password": "synthetic-hamcp809-other"}, None),
            ("other shown value changed", {"verbose": True}, None),
            ("version changed", {}, "1.0.1"),
        )
        for name, change, version in cases:
            with self.subTest(name):
                baseline, supervisor, result = applied()
                supervisor.addons[SLUG]["options"].update(change)
                if version is not None:
                    supervisor.addons[SLUG]["version"] = version
                outcome = verify(supervisor, baseline, result.outcome, result.binding)
                self.assertIsNone(outcome["evidence"]["rollback_descriptor"])
                assert_no_secret(self, outcome)

    def test_partial_read_back_offers_rollback_for_applied_paths_only(self):
        changes = [
            {"path": ["log_level"], "value": "debug"},
            {"path": ["verbose"], "value": True},
        ]
        baseline = plan(OptionsSupervisor(), changes)["baseline"]
        supervisor = OptionsSupervisor()
        result = run(
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=no_hook, provider=sa.PROVIDER_ID
            )
        )
        supervisor.addons[SLUG]["options"]["verbose"] = False
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        self.assertEqual(outcome["mismatch_fields"], ["options_readback_mismatch"])
        self.assertEqual(
            outcome["evidence"]["rollback_descriptor"]["changes"],
            [{"path": ["log_level"], "value": "info"}],
        )

    def test_restarted_process_is_unknown_without_any_read(self):
        baseline, supervisor, result = applied()
        before = len(supervisor.requests)
        outcome = verify(
            supervisor, baseline, result.outcome, result.binding,
            process_instance_id="synthetic-hamcp809-later",
        )
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["mismatch_fields"], ["process_restarted"])
        self.assertEqual(outcome["evidence"]["outcome_class"], "unknown_state")
        self.assertEqual(len(supervisor.requests), before)

    def test_unreachable_addon_is_pending(self):
        baseline, supervisor, result = applied()
        del supervisor.addons[SLUG]
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        self.assertEqual(outcome["status"], "pending")
        self.assertEqual(outcome["mismatch_fields"], ["addon_unavailable"])

    def test_unreadable_record_is_unknown(self):
        baseline, supervisor, result = applied()
        supervisor.addons[SLUG]["schema"] = "not a list"
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["mismatch_fields"], ["read_back_unavailable"])
        self.assertEqual(outcome["evidence"]["outcome_class"], "unknown_state")

    def test_ambiguous_dispatch_never_verifies(self):
        baseline, supervisor, result = applied()
        outcome = verify(supervisor, baseline, "ambiguous", result.binding)
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["mismatch_fields"], ["dispatch_outcome_unknown"])
        self.assertEqual(
            outcome["evidence"]["advisory"],
            {"read_back_matches_sent_body": True, "read_back_matches_prior_options": False},
        )
        self.assertNotIn("rollback_descriptor", outcome["evidence"])

    def test_definitive_refusal_is_not_applied_when_options_are_unchanged(self):
        baseline = planned_baseline()
        supervisor = OptionsSupervisor()
        supervisor.options_reply = (
            400, json.dumps({"result": "error", "message": "x"}).encode()
        )
        result = run(
            gateway(supervisor).dispatch_addon_options(
                SLUG, baseline=baseline, before_dispatch=no_hook, provider=sa.PROVIDER_ID
            )
        )
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        self.assertEqual(outcome["mismatch_fields"], ["supervisor_refused"])
        self.assertEqual(outcome["evidence"]["outcome_class"], "not_applied")
        supervisor.addons[SLUG]["options"]["verbose"] = True
        outcome = verify(supervisor, baseline, result.outcome, result.binding)
        # O6 (A2-R1-08): a refusal whose read-back differs from S2 is
        # readback_mismatch, never unknown_state, and prepares no rollback.
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["mismatch_fields"], ["options_changed_after_refusal"])
        self.assertEqual(outcome["evidence"]["outcome_class"], "readback_mismatch")
        named = outcome["evidence"]["mismatch"]
        self.assertIn(["verbose"], [entry["path"] for entry in named["named"]], named)
        self.assertNotIn("rollback_descriptor", outcome["evidence"])

    def test_unknown_outcome_value_fails_closed(self):
        baseline, supervisor, result = applied()
        with self.assertRaises(LifecycleGatewayError) as caught:
            verify(supervisor, baseline, "applied", result.binding)
        self.assertEqual(caught.exception.category, "invalid_request")
        self.assertTrue(caught.exception.dispatched)

    def test_verification_never_sends(self):
        baseline, supervisor, result = applied()
        sent = len(supervisor.sent_bodies)
        for outcome in ("ok", "ambiguous", "definitive"):
            verify(supervisor, baseline, outcome, result.binding)
        self.assertEqual(len(supervisor.sent_bodies), sent)
        self.assertNotIn("options_validate", supervisor.routes)


if __name__ == "__main__":
    unittest.main()
