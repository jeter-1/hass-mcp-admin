"""HAMCP-779: every new plan passes one strict gate before it has any effect.

``_require_strict_new_plan`` judges the complete new record. It stands before
the older plan for the same target is superseded, before an artifact is
written, before an undo is linked in its source plan and before the record is
saved, in all seven creators. The first class proves the order and the list of
creators from the source; the others run each creator.

``requested_by`` is the probe that reaches the gate alone: every creator stores
the caller's name, and only the dashboard creator screens it earlier. The
second probe is the body of a called script, which is read with the judgement
of the release that stored a plan, so the gate alone refuses its new finds.
Every value is synthetic.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.models import ChangePlan, PlanStatus  # noqa: E402
import hamcp779_finder_corpus as corpus  # noqa: E402
from tests import test_dev14_configuration_plans as dev14  # noqa: E402
from tests import test_hamcp145_input_select_option as select  # noqa: E402
from tests import test_hamcp189_rollback_core_lease as restore_undo  # noqa: E402
from tests import test_hamcp191_batch3 as batch3  # noqa: E402
from tests import test_hamcp191_families as families  # noqa: E402
from tests import test_hamcp213_called_script_effects as called  # noqa: E402
from tests import test_hamcp298_created_object_rollback as created_undo  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
SENSITIVE = "plan_contains_prohibited_sensitive_data"
MARKER = "plan_contains_text_like_a_redaction_marker"

# The finds that are new in this release: beta.25 finds none of them alone.
NEW_FINDS = {name: text for name, (text, _secret, old) in corpus.KINDS.items() if not old}
REFUSED_NAMES = ("Hall lamp [redacted]", "Hall lamp (truncated)", "[Truncated] log view")
ALLOWED_NAMES = ("Redacted hall lamp", "Truncated log", "Hall lamp [red]", "***")

CREATORS = {
    "create_backup_plan", "create_helper_state_plan", "_create_input_select_option_plan",
    "_create_lifecycle_plan", "create_plan", "create_dashboard_update_plan",
    "_create_configuration_plan",
}
GATE = "_require_strict_new_plan"
# What a refused plan must not have done.
EFFECTS = {"_supersede_prior", "persist_rollback_plan", "_record"}


def package_functions():
    """``(file, name, node)`` of every function of the package."""

    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield path.relative_to(PACKAGE).as_posix(), node.name, node


def called_name(node) -> str:
    function = node.func
    return function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")


def calls(node, names):
    return [item for item in ast.walk(node) if isinstance(item, ast.Call) and called_name(item) in names]


def file_bytes(root) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(Path(root).rglob("*")) if path.is_file()
    }


class SourceOrderTests(unittest.TestCase):
    """The list of creators, and the gate's place in each, from the source."""

    def test_these_seven_functions_build_a_plan_and_no_other(self):
        found = {
            (path, name) for path, name, node in package_functions()
            if calls(node, {"ChangePlan"})
        }
        self.assertEqual(found, {("governance/service.py", name) for name in CREATORS})

    def test_the_callers_of_supersession_and_of_the_undo_link(self):
        # ``_create_garage_inverse`` gives a plan that is stored already.
        self.assertEqual(
            {(path, name) for path, name, node in package_functions() if calls(node, {"_supersede_prior"})},
            {("governance/service.py", name) for name in CREATORS},
        )
        self.assertEqual(
            {(path, name) for path, name, node in package_functions() if calls(node, {"persist_rollback_plan"})},
            {("governance/service.py", "_create_configuration_plan"),
             ("f3_runtime/runtime.py", "_create_garage_inverse")},
        )

    def test_the_gate_stands_before_every_effect(self):
        for path, name, node in package_functions():
            if path != "governance/service.py" or name not in CREATORS:
                continue
            with self.subTest(creator=name):
                # A statement of the function's own body: no branch skips it.
                gates = [
                    item for item in node.body
                    if isinstance(item, ast.Expr) and isinstance(item.value, ast.Call)
                    and called_name(item.value) == GATE
                ]
                self.assertEqual(len(gates), 1)
                self.assertEqual(len(calls(node, {GATE})), 1)
                (plan,) = calls(node, {"ChangePlan"})
                self.assertLess(plan.lineno, gates[0].lineno)
                effects = calls(node, EFFECTS) + [
                    item for item in calls(node, {"create"})
                    if ast.unparse(item.func) == "self.dashboard_artifacts.create"
                ]
                self.assertTrue(effects)
                for effect in effects:
                    self.assertLess(gates[0].lineno, effect.lineno, ast.unparse(effect.func))
                # Nothing is stored in the plan after it was judged.
                later = [
                    item for item in ast.walk(node)
                    if isinstance(item, (ast.Assign, ast.AugAssign)) and item.lineno > gates[0].lineno
                    for target in (item.targets if isinstance(item, ast.Assign) else [item.target])
                    if ast.unparse(target).startswith("plan.")
                ]
                self.assertEqual(later, [])


class RefusalChecks:
    """What every refused creation has in common."""

    async def assert_refused(self, call, root, *, text="", reason=SENSITIVE, code=None):
        before = file_bytes(root)
        with self.assertRaises(GovernanceError) as raised:
            await call
        error = raised.exception
        self.assertEqual(error.code, code or ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        self.assertEqual(error.details.get("reason"), reason)
        if text:
            shown = json.dumps(error.details, default=str, ensure_ascii=False) + str(error)
            self.assertNotIn(text, shown)
            self.assertNotIn(json.dumps(text)[1:-1], shown)
        self.assertEqual(file_bytes(root), before)
        return error.details


class OperationalGateTests(RefusalChecks, families.OperationalCreationGateTests):
    """Backup, helper state, reload and restarts, beside an open older plan."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.access = corpus.ACCESS

    def creators(self):
        from tests.test_2_1a_beta2_operational_lifecycle import FakeLifecycleGateway
        from tests.test_2_1a_operational_backup import FakeOperationalGateway
        from tests.test_beta37_exact_helper_state import FakeDependencyRiskReader, FakeHelperStateGateway

        helper = FakeHelperStateGateway()
        return {
            "backup": (
                {"operational_gateway": FakeOperationalGateway()},
                lambda service: service.create_backup_plan(backup_name="Nightly safe backup"),
            ),
            "helper_state": (
                {"helper_state_gateway": helper,
                 "helper_dependency_risk_reader": FakeDependencyRiskReader(helper.entity_id)},
                lambda service: service.create_helper_state_plan(entity_id=helper.entity_id, desired_state="on"),
            ),
            "reload": (
                {"lifecycle_gateway": FakeLifecycleGateway()},
                lambda service: service.create_reload_plan(reload_target="automation"),
            ),
            "restart": (
                {"lifecycle_gateway": FakeLifecycleGateway()},
                lambda service: service.create_home_assistant_restart_plan(),
            ),
        }

    async def test_each_new_find_is_refused_and_the_older_plan_stays_open(self):
        for family, (gateways, create) in self.creators().items():
            service = self.service(**gateways)
            service.sensitive_values = corpus.KNOWN
            prior = (await create(service))["plan"]["plan_id"]
            for name, text in NEW_FINDS.items():
                with self.subTest(family=family, find=name):
                    self.telemetry.caller_id = "caller " + text
                    await self.assert_refused(create(service), self.repository.root, text=text)
                    self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
            self.telemetry.caller_id = "caller [redacted]"
            await self.assert_refused(create(service), self.repository.root, text="[redacted]", reason=MARKER)
            # Control: the same call without such text replaces the older plan.
            self.telemetry.caller_id = "mcp-requester"
            await create(service)
            self.assertEqual(self.repository.get(prior).status, PlanStatus.SUPERSEDED)


class InputSelectGateTests(RefusalChecks, select.InputSelectServiceTestCase):
    async def test_each_new_find_is_refused_and_the_older_plan_stays_open(self):
        self.service.sensitive_values = corpus.KNOWN
        prior = (await self.create_select())["plan"]["plan_id"]
        for name, text in {**NEW_FINDS, "marker": "[redacted]"}.items():
            with self.subTest(find=name):
                self.telemetry.caller_id = "caller " + text
                await self.assert_refused(
                    self.create_select(), self.repository.root, text=text,
                    reason=MARKER if name == "marker" else SENSITIVE,
                )
                self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        self.telemetry.caller_id = "mcp-requester"
        await self.create_select()
        self.assertEqual(self.repository.get(prior).status, PlanStatus.SUPERSEDED)


class DashboardGateTests(RefusalChecks, batch3.DashboardArtifactOrderTests):
    async def test_each_new_find_is_refused_and_the_older_plan_stays_open(self):
        self.service.sensitive_values = corpus.KNOWN
        prior = (await self.create())["plan_id"]
        for name, text in NEW_FINDS.items():
            with self.subTest(find=name):
                self.telemetry.caller_id = "caller " + text
                await self.assert_refused(
                    self.create(), self.repository.root, text=text,
                    reason="dashboard_contains_prohibited_sensitive_data",
                )
        self.telemetry.caller_id = "mcp-requester"
        # The gate itself, behind the earlier screens: a find in the provider's
        # evidence, which only the complete record holds.
        real = self.service._bind_new_plan_policy

        def bind(plan):
            real(plan)
            plan.requested_by = "caller " + corpus.GITHUB

        with patch.object(self.service, "_bind_new_plan_policy", bind):
            await self.assert_refused(self.create(), self.repository.root, text=corpus.GITHUB)
        self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        self.assertEqual([path.stem for path in self.artifacts()], [prior])


class AutomationGateTests(RefusalChecks, families._GovernanceHarness):
    """The contract-v1 automation plan, which had no gate."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.service.sensitive_values = corpus.KNOWN

    async def named(self, alias):
        proposed = copy.deepcopy(families.PLAN_CURRENT)
        proposed["alias"] = alias
        return await self.service.create_plan(
            title="Made-up title", description="Made-up change", operation="update_automation",
            automation_id="fixture", proposed_config=proposed,
        )

    async def test_each_new_find_is_refused_and_the_older_plan_stays_open(self):
        prior = (await self.create())["plan_id"]
        for name, text in {**NEW_FINDS, "marker": "[redacted]"}.items():
            with self.subTest(find=name):
                self.telemetry.caller_id = "caller " + text
                details = await self.assert_refused(
                    self.create(), self.repository.root, text=text,
                    reason=MARKER if name == "marker" else SENSITIVE,
                )
                self.assertEqual(details["resource_id"], "fixture")
                self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        self.telemetry.caller_id = "mcp-caller-a"
        await self.create()
        self.assertEqual(self.repository.get(prior).status, PlanStatus.SUPERSEDED)
        self.assertEqual(self.gateway.writes, 0)

    async def test_a_record_that_cannot_be_judged_is_refused(self):
        with patch.object(ChangePlan, "to_dict", side_effect=ValueError("made-up")):
            await self.assert_refused(self.create(), self.repository.root)
        judge = service_module.persistence_safety_errors

        def whole_record_fails(value, *args, **kwargs):
            if isinstance(value, dict) and "plan_id" in value:
                raise ValueError("made-up")
            return judge(value, *args, **kwargs)

        with patch.object(service_module, "persistence_safety_errors", whole_record_fails):
            await self.assert_refused(self.create(), self.repository.root)

    async def test_names_that_look_like_a_marker(self):
        prior = (await self.create())["plan_id"]
        for name in REFUSED_NAMES:
            with self.subTest(name=name):
                details = await self.assert_refused(
                    self.named(name), self.repository.root, text=name, reason=MARKER,
                    code=ErrorCode.AUTOMATION_VALIDATION_FAILED,
                )
                self.assertEqual(details["resource_id"], "fixture")
        self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        for name in ALLOWED_NAMES:
            with self.subTest(name=name):
                made = await self.named(name)
                self.assertEqual(self.repository.get(made["plan_id"]).proposed_config["alias"], name)

    async def test_the_automation_that_holds_such_text_now(self):
        for text, reason in ((REFUSED_NAMES[0], MARKER), (corpus.GITHUB, None)):
            with self.subTest(text=text):
                self.gateway.configs["fixture"]["alias"] = text
                details = await self.assert_refused(
                    self.named("Hall lamp"), self.repository.root, text=text, reason=reason,
                    code=ErrorCode.AUTOMATION_VALIDATION_FAILED,
                )
                self.assertEqual(details["resource_id"], "fixture")


class ConfigurationGateTests(RefusalChecks, dev14.ConfigurationPlanTestCase):
    """The configuration plan, which had no gate."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.service.sensitive_values = corpus.KNOWN
        self.plans = self.root / "plans"

    async def plan(self, *operations):
        return await self.service.create_configuration_plan(
            title="Made-up title", description="Made-up change", operations=list(operations),
        )

    @staticmethod
    def operation(index, field=None, value=None):
        operation = copy.deepcopy(dev14.hvac_operations()[index])
        operation["depends_on"] = []
        if field:
            operation["proposed_config"][field] = value
        return operation

    async def test_each_new_find_is_refused_and_the_older_plan_stays_open(self):
        prior = (await self.create_automation_plan())["plan_id"]
        for name, text in {**NEW_FINDS, "marker": "[redacted]"}.items():
            with self.subTest(find=name):
                self.telemetry.caller_id = "caller " + text
                details = await self.assert_refused(
                    self.create_automation_plan(), self.plans, text=text,
                    reason=MARKER if name == "marker" else SENSITIVE,
                )
                self.assertEqual(details, {
                    "reason": MARKER if name == "marker" else SENSITIVE,
                    "resource_id": "apply_hvac_comfort", "operation_id": "update_comfort_automation",
                })
                self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        self.telemetry.caller_id = "dev14-mcp-caller"
        await self.create_automation_plan()
        self.assertEqual(self.repository.get(prior).status, PlanStatus.SUPERSEDED)
        self.assertFalse([call for call in self.gateway.calls if call[0] == "write"])

    async def test_names_that_look_like_a_marker(self):
        prior = (await self.create_automation_plan())["plan_id"]
        for index, kind in ((1, "script"), (2, "automation")):
            for name in REFUSED_NAMES:
                with self.subTest(kind=kind, name=name):
                    operation = self.operation(index, "alias", name)
                    details = await self.assert_refused(
                        self.plan(operation), self.plans, text=name, reason=MARKER,
                    )
                    self.assertEqual(
                        (details["resource_id"], details["operation_id"]),
                        (operation["target_id"], operation["operation_id"]),
                    )
            self.assertEqual(self.repository.get(prior).status, PlanStatus.AWAITING_APPROVAL)
        for index, kind in ((1, "script"), (2, "automation")):
            for name in ALLOWED_NAMES:
                with self.subTest(kind=kind, name=name):
                    made = await self.plan(self.operation(index, "alias", name))
                    (stored,) = self.repository.get(made["plan_id"]).operations
                    self.assertEqual(stored.proposed_config["alias"], name)

    async def test_helper_names_that_look_like_a_marker(self):
        # A new helper's name has no brackets by an older rule, so an update.
        target = "input_number.hvac_target"
        self.gateway.configs[("input_number", target)] = {**copy.deepcopy(dev14.PROPOSED_HELPER), "id": "hvac_target"}
        operation = {**self.operation(0), "action": "update"}
        for name in REFUSED_NAMES + ALLOWED_NAMES:
            with self.subTest(name=name):
                operation["proposed_config"]["name"] = name
                if name in REFUSED_NAMES:
                    details = await self.assert_refused(
                        self.plan(copy.deepcopy(operation)), self.plans, text=name, reason=MARKER,
                    )
                    self.assertEqual(details["resource_id"], target)
                    continue
                made = await self.plan(copy.deepcopy(operation))
                (stored,) = self.repository.get(made["plan_id"]).operations
                self.assertEqual(stored.proposed_config["name"], name)

    async def test_the_refusal_names_the_operation_that_holds_the_text(self):
        clean, held = self.operation(1), self.operation(2, "alias", REFUSED_NAMES[0])
        details = await self.assert_refused(self.plan(clean, held), self.plans, reason=MARKER)
        self.assertEqual(details["operation_id"], held["operation_id"])
        # A find of another kind beside it: the general answer.
        both = self.operation(1, "alias", corpus.GITHUB)
        details = await self.assert_refused(self.plan(both, held), self.plans, text=corpus.GITHUB, reason=None)
        self.assertNotIn("operation_id", details)

    async def test_the_object_that_holds_such_text_now(self):
        target = ("automation", "apply_hvac_comfort")
        for text, reason in ((REFUSED_NAMES[1], MARKER), (corpus.SK, None)):
            with self.subTest(text=text):
                self.gateway.configs[target]["alias"] = text
                details = await self.assert_refused(
                    self.create_automation_plan(), self.plans, text=text, reason=reason,
                )
                self.assertEqual(details["resource_id"], "apply_hvac_comfort")

    async def test_a_called_script_with_only_a_new_find(self):
        # It is read as before, so its body is in the record and the gate
        # refuses; a script with an older find stays unresolved, as before.
        caller = called.rc.automation(called.run())
        self.gateway.configs[("automation", "made_up_caller")] = {**copy.deepcopy(caller), "id": "made_up_caller"}
        operation = {
            "operation_id": "caller", "resource_type": "automation", "action": "update",
            "target_id": "made_up_caller", "depends_on": [],
            "proposed_config": {**copy.deepcopy(caller), "description": "Made-up change"},
        }
        script = ("script", called.GARAGE_SCRIPT)
        for name, (text, _secret, old) in corpus.KINDS.items():
            with self.subTest(find=name):
                self.gateway.configs[script] = {
                    **copy.deepcopy(called.CLOSE_WITH_RETRY), "description": "It read " + text,
                }
                if not old:
                    details = await self.assert_refused(self.plan(operation), self.plans, text=text)
                    self.assertEqual(details["resource_id"], "made_up_caller")
                    continue
                made = await self.plan(operation)
                (stored,) = self.repository.get(made["plan_id"]).operations
                self.assertEqual(
                    stored.called_scripts["scripts"][called.GARAGE_SCRIPT],
                    {"unresolved": "called_script_unreadable"},
                )


class UndoGateTests(RefusalChecks, created_undo.CreatedObjectRollbackTestCase):
    """A refused undo leaves its source plan as it was: the gate stands before
    the branch that saves the link to the undo in the source plan."""

    async def test_a_refused_undo_changes_nothing(self):
        self.service.sensitive_values = corpus.KNOWN
        source = await self.created(("automation", "made_up_lamp"))
        for name, text in NEW_FINDS.items():
            with self.subTest(find=name):
                self.telemetry.caller_id = "caller " + text
                await self.assert_refused(
                    self.service.rollback_change(source["plan_id"]), self.root / "plans", text=text,
                )
                self.assertFalse(self.service._load(source["plan_id"]).rollback.request_id)
        # Control: without such text the undo is made and linked.
        self.telemetry.caller_id = "mcp-requester"
        undo = await self.service.rollback_change(source["plan_id"])
        self.assertEqual(
            self.service._load(source["plan_id"]).rollback.request_id, undo["rollback_plan_id"]
        )


class RestoreUndoGateTests(RefusalChecks, restore_undo.RollbackCoreLeaseTests):
    """The undo that restores several objects saves its plan and the link in one
    step of its own (``persist_rollback_plan``); the gate stands before it."""

    async def test_a_refused_undo_changes_nothing(self):
        self.service.sensitive_values = corpus.KNOWN
        source = await self.applied(await self.create_retry_plan())
        self.runtime.core_runtime = restore_undo.LeaseCore()
        with patch.object(
            self.runtime, "persist_rollback_plan", wraps=self.runtime.persist_rollback_plan
        ) as persist:
            for name, text in list(NEW_FINDS.items())[:3]:
                with self.subTest(find=name):
                    self.telemetry.caller_id = "caller " + text
                    await self.assert_refused(
                        self.service.rollback_change(source["plan_id"], source["plan_hash"]),
                        self.root / "plans", text=text,
                    )
                    self.assertFalse(self.service._load(source["plan_id"]).rollback.request_id)
            persist.assert_not_called()
            # Control: without such text this very step makes and links the undo.
            self.telemetry.caller_id = "mcp-requester"
            undo = await self.service.rollback_change(source["plan_id"], source["plan_hash"])
            persist.assert_called_once()
        self.assertEqual(
            self.service._load(source["plan_id"]).rollback.request_id, undo["rollback_plan_id"]
        )


# The bases bring their own tests, which run in their own modules.
for _case in (
    OperationalGateTests, DashboardGateTests, InputSelectGateTests, RestoreUndoGateTests,
):
    for _name in dir(_case):
        if _name.startswith("test_") and _name not in vars(_case):
            setattr(_case, _name, None)
del _case, _name


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite(
        loader.loadTestsFromTestCase(case) for case in (
            SourceOrderTests, OperationalGateTests, InputSelectGateTests, DashboardGateTests,
            AutomationGateTests, ConfigurationGateTests, UndoGateTests,
            RestoreUndoGateTests,
        )
    )


if __name__ == "__main__":
    unittest.main()
