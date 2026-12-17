"""HAMCP-782: a refused revalidation stops every lane's later Core dispatch.

Each acceptance or lane script that mirrors the MCP route makes its Core-bound
calls through one step function. The step acquires a lease, installs a
request-bound ``core_dispatch_authorizer`` that calls ``runtime.revalidate``
before a later Core dispatch, and closes the request with ``runtime.finish``.
This test runs each of those 15 steps unmodified. The three module-level steps
are imported and called. The twelve nested inside a script's live-only body
are compiled from the script's own AST node, unchanged, with their free names
bound to offline doubles. The request context is the real one
(``begin_request``, ``end_request``, ``current_telemetry``). The tool or
service double asks ``current_telemetry().authorize_core_dispatch()`` before
every Core dispatch, as the providers do, and sends nothing once it refuses.
A step that moves or disappears fails the census or its lookup by name, never
silently passes. No Docker, network or Home Assistant.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import contextmanager
import copy
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path[:0] = [str(SCRIPTS), str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    current_telemetry,
    end_request,
)

DASHBOARD = "dashboard_analysis_disposable_acceptance.py"
# Every runtime.revalidate call under scripts/, in source order per file:
# (enclosing function path of the call, the step that runs it, the form).
# "consume" is a closure that consumes on the first dispatch and revalidates
# on later ones; "upfront" is a lambda installed after the step consumed.
SITES = {
    "alarmo_inspection_contract_acceptance.py": (
        ("_run_disposable.inspection.<lambda>", "_run_disposable.inspection", "upfront"),),
    "automation_baseline_contract_acceptance.py": (
        ("_run_disposable.request.<lambda>", "_run_disposable.request", "upfront"),),
    "configuration_delete_contract_acceptance.py": (
        ("_run_disposable.plan.authorize", "_run_disposable.plan", "consume"),),
    "core_tool_coverage_lane.py": (
        ("call_tool.authorize_core_dispatch", "call_tool", "consume"),),
    "created_object_contract_acceptance.py": (
        ("run.routed.authorize", "run.routed", "consume"),),
    DASHBOARD: (
        ("scenario.run_case.<lambda>", "scenario.run_case", "upfront"),),
    "entity_metadata_contract_acceptance.py": (
        ("_run_disposable.plan.authorize", "_run_disposable.plan", "consume"),),
    "marketplace_read_contract_acceptance.py": (
        ("run.routed.authorize", "run.routed", "consume"),),
    "real_ha_contract_tests.py": (
        ("_call_native_search.authorize_core_dispatch", "_call_native_search", "consume"),),
    "security_metadata_contract_acceptance.py": (
        ("run.routed.authorize", "run.routed", "consume"),),
    "seq13_contract_acceptance.py": (
        ("_run_disposable.plan.authorize", "_run_disposable.plan", "consume"),),
    "seq15_contract_acceptance.py": (
        ("_run_disposable.routed.authorize", "_run_disposable.routed", "consume"),),
    "thread_matter_topology_a2_acceptance.py": (
        ("_exercise.routed.authorize", "_exercise.routed", "consume"),),
    "thread_matter_topology_contract_acceptance.py": (
        ("_health_call.authorize", "_health_call", "consume"),
        ("run.routed.authorize", "run.routed", "consume"),
    ),
}
SITE_COUNT, SCRIPT_COUNT = 15, 14

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
LEASE, COMMITS = "synthetic-lease", ("synthetic-commit",)
REQUIREMENTS = ("synthetic.capability",)
ARGUMENTS = {"synthetic": "argument"}
CALLER = "hamcp782-synthetic-caller"
DISPATCHES = 3
LIFECYCLE = frozenset({"acquire", "consume", "revalidate", "finish", "release", "refused"})
SUCCESS = {"success": True, "data": {"synthetic": True}}
REFUSAL = {"success": False, "error": {"code": "HAMCP782_SYNTHETIC_REFUSAL"}}


class ExtractionError(AssertionError):
    """A pinned step could not be found exactly; never a silent pass."""


class Refused(Exception):
    """The provider double refused a Core command (nothing was sent)."""


class StepFailed(Exception):
    """A lane's own ``require`` check failed."""


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _function_path(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    names = []
    while node is not None:
        if isinstance(node, FUNCTIONS):
            names.append("<lambda>" if isinstance(node, ast.Lambda) else node.name)
        node = parents.get(node)
    return ".".join(reversed(names))


def _is_revalidate(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "revalidate")


def revalidate_paths(tree: ast.AST) -> tuple[str, ...]:
    parents = _parents(tree)
    calls = sorted((node for node in ast.walk(tree) if _is_revalidate(node)),
                   key=lambda node: (node.lineno, node.col_offset))
    return tuple(_function_path(call, parents) for call in calls)


def locate_step(tree: ast.AST, step_path: str, where: str) -> ast.AsyncFunctionDef | ast.FunctionDef:
    parents = _parents(tree)
    found = [node for node in ast.walk(tree)
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and _function_path(node, parents) == step_path]
    if len(found) != 1:
        raise ExtractionError(f"{where}: expected exactly one step {step_path!r}, found {len(found)}")
    return found[0]


class TrueMutant(ast.NodeTransformer):
    """Replace the step's revalidate call with True (the step lets every dispatch through)."""

    def visit_Call(self, node):  # noqa: N802
        if _is_revalidate(node):
            return ast.copy_location(ast.Constant(value=True), node)
        return self.generic_visit(node)


def carries_refusal(value) -> bool:
    if value == REFUSAL:
        return True
    if isinstance(value, str):
        try:
            return json.loads(value) == REFUSAL
        except ValueError:
            return False
    if isinstance(value, (tuple, list)):
        # A refusal wrapped beside a success item is not a refusal (R769-09).
        return any(carries_refusal(item) for item in value) and not any(carries_success(item) for item in value)
    return False


def carries_success(value) -> bool:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return False
    if isinstance(value, dict):
        return value.get("success") is True
    if isinstance(value, (tuple, list)):
        return any(carries_success(item) for item in value)
    return False


class SyntheticRuntime:
    def __init__(self, decisions, calls):
        self.decisions, self.calls, self.overrun = list(decisions), calls, []
        self.finished = False
        self.probing = False
        self.telemetry = lambda: None
        self.authorized_during_finish = []

    def acquire(self, requirements, target=None):
        self.calls.append(("acquire",))
        return LEASE

    def consume(self, lease):
        if self.probing:
            return COMMITS
        self.calls.append(("consume", lease))
        return COMMITS

    def revalidate(self, lease, commits):
        if self.probing:
            return True
        self.calls.append(("revalidate", lease, commits))
        if self.finished:
            # As coordinator.validate_commits: a finished commit never revalidates.
            self.overrun.append("revalidate_after_finish")
            return False
        if not self.decisions:
            self.overrun.append("revalidate")
            return False
        return self.decisions.pop(0)

    def finish(self, commits):
        self.calls.append(("finish", commits))
        self.finished = True
        telemetry = self.telemetry()
        if telemetry is not None:
            # Was the request's authorizer already closed when finish ran? Ask it
            # with the runtime answering yes and recording nothing (R769-09).
            self.probing = True
            try:
                self.authorized_during_finish.append(telemetry.authorize_core_dispatch())
            finally:
                self.probing = False
        return True

    def release(self, lease):
        self.calls.append(("release", lease))
        return True


class Harness:
    """The step's runtime and its Core-dispatching tool or service double."""

    def __init__(self, decisions, mode: str):
        self.calls: list[tuple] = []
        self.runtime = SyntheticRuntime(decisions, self.calls)
        self.mode = mode
        self.sent: list[int] = []
        self.refused_at = None
        self.telemetry = None
        self.runtime.telemetry = lambda: self.telemetry
        harness = self

        class Tool:
            async def run(self, arguments):
                return await harness.dispatch(json.dumps)

        class Service:
            def __getattr__(self, name):
                return harness.work

        self.tool, self.service = Tool(), Service()

    async def dispatch(self, reply):
        # The provider boundary: each Core command asks the current request's
        # authorizer first and nothing is sent once it refuses.
        for index in range(DISPATCHES):
            # Read per dispatch, as the real provider boundary does (R769-09).
            telemetry = current_telemetry()
            if telemetry is not None:
                self.telemetry = telemetry
            if (telemetry is None or telemetry.core_dispatch_authorizer is None
                    or not telemetry.authorize_core_dispatch()):
                self.refused_at = index
                self.calls.append(("refused", index))
                if self.mode == "raise":
                    raise Refused(index)
                return reply(REFUSAL)
            self.sent.append(index)
        return reply(SUCCESS)

    async def work(self, *_args, **_kwargs):
        return await self.dispatch(dict)


def _requirements(*_args, **_kwargs):
    return REQUIREMENTS


def _no_target(*_args, **_kwargs):
    return None


def _route(**names):
    return {"begin_request": begin_request, "end_request": end_request,
            "static_tool_requirements": _requirements, "static_tool_target": _no_target, **names}


def _validate(arguments):
    return arguments


# Each binding returns (free names or module attributes, call, reply_raises):
# the names the step reads from its enclosing scope (nested) or the module
# attributes patched for it (module level), how the step is called, and the
# exception the step's own success check raises on a refusal reply (None when
# the step returns the reply to its caller).
def bind_alarmo(h):
    async def start(*_args):
        return "synthetic-measurement"

    async def finish(*_args):
        return {}

    return {
        "runtime": h.runtime, "begin_request": begin_request, "end_request": end_request,
        "c": SimpleNamespace(CORE_REQUIREMENTS=REQUIREMENTS, command_payload=lambda *args: args),
        "start": start, "finish": finish, "websocket": SimpleNamespace(),
        "IntegrationInspectionService": lambda provider: provider,
        "AlarmoProvider": lambda capture, runtime: SimpleNamespace(),
        "patch": patch, "INTEGRATION_INSPECTION": SimpleNamespace(service=None),
        "registered_tool": lambda: h.tool, "targets": ("alarm_control_panel.synthetic",), "json": json,
    }, lambda step: step(), AssertionError


def bind_automation_baseline(h):
    return {
        "begin_request": begin_request, "end_request": end_request,
        "c": SimpleNamespace(REQUIREMENTS=REQUIREMENTS), "patch": patch,
        "AUTOMATION_BASELINE_CAPTURE": SimpleNamespace(service=None),
        "registered_tool": lambda: h.tool, "json": json,
    }, lambda step: step(h.runtime, SimpleNamespace(), dict(ARGUMENTS)), None


def bind_configuration_delete(h):
    return _route(TOOL="synthetic_tool"), lambda step: step(h.runtime, h.service, ARGUMENTS), None


def bind_call_tool(h):
    return ({"_registered": lambda name: h.tool},
            lambda step: step(h.runtime, "create_backup_plan", {}), None)


def bind_created_object(h):
    return (_route(CALLER=CALLER),
            lambda step: step(h.runtime, "synthetic_tool", ARGUMENTS, h.work), None)


def bind_dashboard(h):
    async def command(payload):
        if payload["type"].endswith("/start"):
            return {"interval_id": "synthetic-interval"}
        h.calls.append(("observer_finish", payload["interval_id"], current_telemetry() is None))
        return {}

    @contextmanager
    def observe_wire(*_args):
        yield

    def require(condition, message):
        if not condition:
            raise StepFailed(message)

    return {
        "ws": SimpleNamespace(command=command), "OBSERVER": "synthetic_observer",
        "PATH": "synthetic-dashboard", "begin_request": begin_request, "end_request": end_request,
        "core": h.runtime, "c": SimpleNamespace(REQUIREMENTS=REQUIREMENTS, PAGE_BYTES=1 << 20),
        "observe_wire": observe_wire, "core_url": "http://synthetic.invalid", "mcp_url": "http://synthetic.invalid",
        "asyncio": asyncio, "tool": h.tool, "json": json, "require": require,
        "SENTINEL": "synthetic-sentinel", "token": "synthetic-home-assistant-token",
        "save": lambda *_args: None, "lane": SimpleNamespace(out=Path("synthetic-out")),
    }, lambda step: step("synthetic-case", {"url_path": "synthetic-dashboard"}, True, 0, 0), StepFailed


def bind_entity_metadata(h):
    return (_route(TOOL="synthetic_tool", service=h.service),
            lambda step: step(h.runtime, ARGUMENTS), None)


def bind_marketplace(h):
    return (_route(CALLER=CALLER, MARKETPLACE_TOOL="synthetic_tool", validate_arguments=_validate),
            lambda step: step(h.runtime, h.service, ARGUMENTS), None)


def bind_native_search(h):
    real = importlib.import_module("real_ha_contract_tests").native_search
    double = SimpleNamespace(SEARCH=SimpleNamespace(configure=lambda *_args, **_kwargs: None),
                             NAME=real.NAME, registered_tool=lambda: h.tool)
    return ({"native_search": double},
            lambda step: step(SimpleNamespace(), h.runtime, SimpleNamespace(), {"query": "synthetic"}), None)


def bind_security_metadata(h):
    class Service:
        async def metadata(self, arguments):
            # The service records its bounded summary on the request, as the real one does.
            report = await h.work(arguments)
            current_telemetry().audit_context["security_metadata_summary"] = {"synthetic": True}
            return report

    return (_route(CALLER=CALLER, CAPABILITY="synthetic.capability", validate_arguments=_validate),
            lambda step: step(h.runtime, Service(), ARGUMENTS), None)


def bind_seq13(h):
    return (_route(lane={"key": "synthetic"}, caller=CALLER, tool="synthetic_plan", service=h.service),
            lambda step: step(h.runtime, ARGUMENTS), None)


def bind_seq15(h):
    return (_route(lane={"key": "synthetic"}, caller=CALLER),
            lambda step: step(h.runtime, "synthetic_tool", ARGUMENTS, h.work), None)


def bind_topology_a2(h):
    return (_route(runtime=h.runtime, CALLER=CALLER, TOOL="synthetic_tool", service=h.service,
                   validate_arguments=_validate),
            lambda step: step(ARGUMENTS), None)


def bind_health_call(h):
    double = SimpleNamespace(SEARCH=SimpleNamespace(configure=lambda *_args, **_kwargs: None))
    return ({"native_search": double, "registered_system_health_tool": lambda: h.tool},
            lambda step: step(SimpleNamespace(), h.runtime, {}, lambda _configured: None, "hamcp782-health"), None)


def bind_topology(h):
    return (_route(CALLER=CALLER, CORE_REQUIREMENTS=REQUIREMENTS, validate_arguments=_validate),
            lambda step: step(h.runtime, h.service, ARGUMENTS), None)


BINDINGS = {
    ("alarmo_inspection_contract_acceptance.py", "_run_disposable.inspection"): bind_alarmo,
    ("automation_baseline_contract_acceptance.py", "_run_disposable.request"): bind_automation_baseline,
    ("configuration_delete_contract_acceptance.py", "_run_disposable.plan"): bind_configuration_delete,
    ("core_tool_coverage_lane.py", "call_tool"): bind_call_tool,
    ("created_object_contract_acceptance.py", "run.routed"): bind_created_object,
    (DASHBOARD, "scenario.run_case"): bind_dashboard,
    ("entity_metadata_contract_acceptance.py", "_run_disposable.plan"): bind_entity_metadata,
    ("marketplace_read_contract_acceptance.py", "run.routed"): bind_marketplace,
    ("real_ha_contract_tests.py", "_call_native_search"): bind_native_search,
    ("security_metadata_contract_acceptance.py", "run.routed"): bind_security_metadata,
    ("seq13_contract_acceptance.py", "_run_disposable.plan"): bind_seq13,
    ("seq15_contract_acceptance.py", "_run_disposable.routed"): bind_seq15,
    ("thread_matter_topology_a2_acceptance.py", "_exercise.routed"): bind_topology_a2,
    ("thread_matter_topology_contract_acceptance.py", "_health_call"): bind_health_call,
    ("thread_matter_topology_contract_acceptance.py", "run.routed"): bind_topology,
}


class Site:
    """One pinned step, found by name in the script's current source."""

    def __init__(self, script: str, step_path: str, form: str):
        self.script, self.step_path, self.form = script, step_path, form
        self.path = SCRIPTS / script
        self.where = f"scripts/{script}:{step_path}"
        tree = ast.parse(self.path.read_text(encoding="utf-8"), filename=str(self.path))
        self.node = locate_step(tree, step_path, self.where)
        self.module_level = "." not in step_path
        self.bind = BINDINGS[(script, step_path)]

    async def run(self, harness: Harness, mutate_true: bool = False):
        names, call, _ = self.bind(harness)
        if self.module_level:
            module = importlib.import_module(self.path.stem)
            function = getattr(module, self.step_path)
            if function.__code__.co_firstlineno != self.node.lineno:
                raise ExtractionError(f"{self.where}: the imported step is not the located one")
            if not mutate_true:
                with patch.multiple(module, **names):
                    return await call(function)
            namespace = {**vars(module), **names}
        else:
            namespace = {"__name__": "hamcp782_" + self.path.stem, **names}
        node = TrueMutant().visit(copy.deepcopy(self.node)) if mutate_true else self.node
        module_ast = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
        exec(compile(module_ast, str(self.path), "exec"), namespace)  # noqa: S102 - the script's own step
        return await call(namespace[self.node.name])


def all_sites() -> list[Site]:
    return [Site(script, step, form) for script, pinned in SITES.items() for _, step, form in pinned]


class Outcome(SimpleNamespace):
    pass


async def execute(site: Site, decisions, mode: str, mutate_true: bool = False) -> Outcome:
    harness = Harness(decisions, mode)

    async def isolated():
        # Its own task, so its own copy of the request context: a step that
        # failed to restore the context cannot leak into the next run.
        before = current_telemetry()
        result = error = None
        try:
            result = await site.run(harness, mutate_true)
        except Exception as raised:  # noqa: BLE001 - the step's failure is the observation
            error = raised
        return before, current_telemetry(), result, error

    before, after, result, error = await asyncio.create_task(isolated())
    outcome = Outcome(
        mode=mode, result=result, error=error, before=before, after=after,
        sent=list(harness.sent), refused_at=harness.refused_at, calls=list(harness.calls),
        overrun=list(harness.runtime.overrun), reply_raises=site.bind(Harness([], mode))[2],
        authorized_after_exit=None, calls_after_probe=None,
        authorized_during_finish=list(harness.runtime.authorized_during_finish),
    )
    if site.form == "consume" and harness.telemetry is not None:
        # After the step, a dispatch on its request must be refused without
        # touching the runtime. (An up-front lambda stays installed; HAMCP-821.)
        outcome.authorized_after_exit = harness.telemetry.authorize_core_dispatch()
        outcome.calls_after_probe = list(harness.calls)
    return outcome


class LaneRevalidationCensusTests(unittest.TestCase):
    def test_every_script_revalidate_site_is_pinned(self):
        found = {}
        for path in sorted(SCRIPTS.rglob("*.py")):
            paths = revalidate_paths(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
            if paths:
                found[path.relative_to(SCRIPTS).as_posix()] = paths
        self.assertEqual(found, {script: tuple(call for call, _, _ in pinned) for script, pinned in SITES.items()})
        self.assertEqual(len(SITES), SCRIPT_COUNT)
        self.assertEqual(sum(len(pinned) for pinned in SITES.values()), SITE_COUNT)
        for script, pinned in SITES.items():
            for call, step, _ in pinned:
                self.assertTrue(call.startswith(step + "."), f"{script}: {call} is not inside {step}")
        self.assertEqual(set(BINDINGS), {(script, step) for script, pinned in SITES.items() for _, step, _ in pinned})

    def test_a_missing_or_duplicated_step_fails_loudly(self):
        tree = ast.parse("async def main():\n    async def routed():\n        pass\n"
                         "async def other():\n    async def routed():\n        pass\n")
        with self.assertRaisesRegex(ExtractionError, r"expected exactly one step 'main\.plan', found 0"):
            locate_step(tree, "main.plan", "synthetic.py")
        self.assertEqual(locate_step(tree, "main.routed", "synthetic.py").name, "routed")
        doubled = ast.parse("async def main():\n    async def routed():\n        pass\n"
                            "    async def routed():\n        pass\n")
        with self.assertRaisesRegex(ExtractionError, r"expected exactly one step 'main\.routed', found 2"):
            locate_step(doubled, "main.routed", "synthetic.py")


class LaneRevalidationRefusalTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.sites = all_sites()
        assert len(cls.sites) == SITE_COUNT, len(cls.sites)

    def assert_refused(self, site: Site, outcome: Outcome, decisions) -> None:
        """The refused dispatch fails the step, sends nothing, finishes the commit and closes the request."""
        where = f"{site.where} [{outcome.mode}]"
        refused = (1 if site.form == "consume" else 0) + decisions.index(False)
        if outcome.mode == "raise":
            self.assertIsInstance(outcome.error, Refused, where)
            self.assertEqual(outcome.error.args, (refused,), where)
        elif outcome.reply_raises is not None:
            self.assertIsInstance(outcome.error, outcome.reply_raises, where)
        else:
            self.assertIsNone(outcome.error, where)
            self.assertTrue(carries_refusal(outcome.result), where)
        self.assertEqual(outcome.refused_at, refused, where)
        self.assertEqual(outcome.sent, list(range(refused)), where)
        # One ordered lifecycle: a single acquire and consume, one revalidate per
        # later dispatch, the refusal, and only then finish; never a release (R769-06).
        self.assertEqual([call for call in outcome.calls if call[0] in LIFECYCLE],
                         [("acquire",), ("consume", LEASE)] + [("revalidate", LEASE, COMMITS)] * len(decisions)
                         + [("refused", refused), ("finish", COMMITS)], where)
        self.assertEqual(outcome.overrun, [], where)
        self.assertIsNone(outcome.before, where)
        self.assertIsNone(outcome.after, where)
        if site.form == "consume":
            # The request's authorizer is closed with the request.
            self.assertIs(outcome.authorized_after_exit, False, where)
            self.assertEqual(outcome.calls_after_probe, outcome.calls, where)
            # It is closed before finish, so a failing finish cannot leave it open (R769-09).
            self.assertEqual(outcome.authorized_during_finish, [False], where)
        if site.script == DASHBOARD:
            names = [call[0] for call in outcome.calls]
            self.assertIn("observer_finish", names, where)
            self.assertLess(names.index("finish"), names.index("observer_finish"), where)
            # The request is closed before the observer's finish (R769-08).
            self.assertIs(outcome.calls[names.index("observer_finish")][2], True, where)

    async def test_a_refused_revalidation_fails_the_step_sends_nothing_and_finishes_the_commit(self):
        for site in self.sites:
            for mode in ("raise", "reply"):
                with self.subTest(site=site.where, mode=mode):
                    self.assert_refused(site, await execute(site, [False], mode), [False])

    async def test_an_earlier_successful_revalidation_does_not_carry_over_to_a_later_refusal(self):
        for site in self.sites:
            for mode in ("raise", "reply"):
                with self.subTest(site=site.where, mode=mode):
                    self.assert_refused(site, await execute(site, [True, False], mode), [True, False])

    async def test_a_true_mutant_at_each_site_is_caught(self):
        # The step with its revalidate call replaced by True lets every later
        # dispatch through; the refusal assertions must reject it.
        for site in self.sites:
            for mode in ("raise", "reply"):
                with self.subTest(site=site.where, mode=mode):
                    outcome = await execute(site, [False], mode, mutate_true=True)
                    self.assertNotIn("revalidate", [call[0] for call in outcome.calls])
                    # The mutant ran and let every dispatch through (R769-07).
                    self.assertIsNone(outcome.refused_at)
                    self.assertEqual(outcome.sent, list(range(DISPATCHES)))
                    if outcome.reply_raises is None:
                        self.assertIsNone(outcome.error)
                    with self.assertRaises(AssertionError):
                        self.assert_refused(site, outcome, [False])


if __name__ == "__main__":
    unittest.main()
