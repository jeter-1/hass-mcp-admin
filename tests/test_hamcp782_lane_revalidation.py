"""HAMCP-782: a refused revalidation stops every lane's later Core dispatch.

Each acceptance or lane script that mirrors the MCP route installs a
request-bound ``core_dispatch_authorizer`` that calls ``runtime.revalidate``
for a later Core dispatch, and closes the request with ``runtime.finish``.
Those closures sit inside live-only ``main()`` bodies, so this test extracts
the real authorizer, the real consume statement (for the up-front form) and
the real ``finally`` block of every site by AST and runs them against a
synthetic runtime, behind the production provider gate
``RequestTelemetry.authorize_core_dispatch``. Extraction fails loudly: a site
that moves, changes shape or disappears fails the census or the extraction,
never silently passes. No Docker, network or Home Assistant.
"""
from __future__ import annotations

import ast
import builtins
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta")]
from ha_mcp_engineering.request_context import RequestTelemetry  # noqa: E402

# Every runtime.revalidate call under scripts/: file -> enclosing function
# path of each call, in source order, and its authorizer form. "consume" is a
# closure that consumes on the first dispatch and revalidates on later ones;
# "upfront" is a lambda installed after the script consumed the lease.
SITES = {
    "alarmo_inspection_contract_acceptance.py": (("_run_disposable.inspection.<lambda>", "upfront"),),
    "automation_baseline_contract_acceptance.py": (("_run_disposable.request.<lambda>", "upfront"),),
    "configuration_delete_contract_acceptance.py": (("_run_disposable.plan.authorize", "consume"),),
    "core_tool_coverage_lane.py": (("call_tool.authorize_core_dispatch", "consume"),),
    "created_object_contract_acceptance.py": (("run.routed.authorize", "consume"),),
    "dashboard_analysis_disposable_acceptance.py": (("scenario.run_case.<lambda>", "upfront"),),
    "entity_metadata_contract_acceptance.py": (("_run_disposable.plan.authorize", "consume"),),
    "marketplace_read_contract_acceptance.py": (("run.routed.authorize", "consume"),),
    "real_ha_contract_tests.py": (("_call_native_search.authorize_core_dispatch", "consume"),),
    "security_metadata_contract_acceptance.py": (("run.routed.authorize", "consume"),),
    "seq13_contract_acceptance.py": (("_run_disposable.plan.authorize", "consume"),),
    "seq15_contract_acceptance.py": (("_run_disposable.routed.authorize", "consume"),),
    "thread_matter_topology_a2_acceptance.py": (("_exercise.routed.authorize", "consume"),),
    "thread_matter_topology_contract_acceptance.py": (
        ("_health_call.authorize", "consume"),
        ("run.routed.authorize", "consume"),
    ),
}
SITE_COUNT, SCRIPT_COUNT = 15, 14
# Lane bookkeeping in a step's finally that touches neither the request nor
# its authority (the dashboard lane closes its observer interval and saves
# artifacts there). It is left out of the extracted step, and the count is
# pinned so a new statement there is a loud change.
BOOKKEEPING = {"dashboard_analysis_disposable_acceptance.py": 3}

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
LEASE, COMMITS, TOKEN = object(), ("synthetic-commit",), object()
DISPATCHES = 3


class ExtractionError(AssertionError):
    """A pinned site could not be extracted exactly; never a silent pass."""


class Refused(Exception):
    """The provider gate refused a Core command (nothing was sent)."""


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _function_path(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    names = []
    while node in parents or isinstance(node, FUNCTIONS):
        if isinstance(node, FUNCTIONS):
            names.append("<lambda>" if isinstance(node, ast.Lambda) else node.name)
        node = parents.get(node)
        if node is None:
            break
    return ".".join(reversed(names))


def _is_revalidate(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "revalidate")


def revalidate_calls(path: Path) -> list[tuple[ast.Call, str, dict]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parents = _parents(tree)
    calls = [node for node in ast.walk(tree) if _is_revalidate(node)]
    calls.sort(key=lambda node: (node.lineno, node.col_offset))
    return [(call, _function_path(call, parents), parents) for call in calls]


def _walk_own(node: ast.AST):
    """Walk a function body without entering nested functions."""
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, FUNCTIONS):
            yield from _walk_own(child)


def _one(items: list, what: str, where: str):
    if len(items) != 1:
        raise ExtractionError(f"{where}: expected exactly one {what}, found {len(items)}")
    return items[0]


class Site:
    """The real authorizer, consume and finally of one revalidate call."""

    def __init__(self, script: str, call: ast.Call, path: str, parents: dict, form: str):
        where = f"scripts/{script}:{call.lineno} ({path})"
        self.where, self.form = where, form
        if not (isinstance(call.func.value, ast.Name) and len(call.args) == 2
                and all(isinstance(arg, ast.Name) for arg in call.args)
                and call.args[1].id == "commits" and not call.keywords):
            raise ExtractionError(f"{where}: revalidate is not <runtime>.revalidate(<lease>, commits)")
        self.runtime, self.lease = call.func.value.id, call.args[0].id
        authorizer = parents[call]
        while not isinstance(authorizer, FUNCTIONS):
            authorizer = parents[authorizer]
        step = parents[authorizer]
        while not isinstance(step, FUNCTIONS):
            step = parents[step]
        own = list(_walk_own(step))
        installs = [
            node for node in own
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Attribute)
            and node.targets[0].attr == "core_dispatch_authorizer"
            and (node.value is authorizer
                 or (isinstance(node.value, ast.Name) and isinstance(authorizer, ast.FunctionDef)
                     and node.value.id == authorizer.name))
        ]
        _one(installs, "install of the authorizer into core_dispatch_authorizer", where)
        if form == "consume":
            if not isinstance(authorizer, ast.FunctionDef):
                raise ExtractionError(f"{where}: expected a consume-on-first-dispatch closure")
            nonlocal_commits = [node for node in ast.walk(authorizer)
                                if isinstance(node, ast.Nonlocal) and "commits" in node.names]
            _one(nonlocal_commits, "nonlocal commits", where)
            self.setup = [authorizer]
            self.authorizer = ast.Name(id=authorizer.name, ctx=ast.Load())
        elif form == "upfront":
            if not isinstance(authorizer, ast.Lambda):
                raise ExtractionError(f"{where}: expected an up-front lambda authorizer")
            consumes = [
                node for node in own
                if isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "commits"
                and any(isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "consume" for inner in ast.walk(node.value))
            ]
            self.setup = [_one(consumes, "commits = <runtime>.consume(...)", where)]
            self.authorizer = authorizer
        else:
            raise ExtractionError(f"{where}: unknown form {form!r}")
        finals = [
            node for node in own
            if isinstance(node, ast.Try) and any(
                isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
                and inner.func.attr == "finish" and isinstance(inner.func.value, ast.Name)
                and inner.func.value.id == self.runtime
                for inner in ast.walk(ast.Module(body=node.finalbody, type_ignores=[])))
        ]
        finalbody = _one(finals, f"try whose finally calls {self.runtime}.finish", where).finalbody
        request = {self.runtime, self.lease, "commits", "telemetry", "end_request", "token", "context"}
        self.finalbody, self.bookkeeping = [], 0
        for statement in finalbody:
            used = {node.id for node in ast.walk(statement) if isinstance(node, ast.Name)}
            if used & request and used - request - set(dir(builtins)):
                raise ExtractionError(f"{where}: a finally statement mixes the request with {sorted(used - request)}")
            if used & request:
                self.finalbody.append(statement)
            else:
                self.bookkeeping += 1
        expected = BOOKKEEPING.get(script, 0)
        if self.bookkeeping != expected:
            raise ExtractionError(f"{where}: {self.bookkeeping} finally statements outside the request, pinned {expected}")
        self.call = call

    def compile(self, mutate_true: bool = False):
        """Build ``step(<runtime>, <lease>, telemetry, end_request, dispatch, token, context)``."""
        setup = [ast.fix_missing_locations(node) for node in self.setup]
        authorizer = self.authorizer
        if mutate_true:
            class TrueMutant(ast.NodeTransformer):
                def visit_Call(inner, node):  # noqa: N805
                    if _is_revalidate(node):
                        return ast.copy_location(ast.Constant(value=True), node)
                    return inner.generic_visit(node)
            setup = [TrueMutant().visit(_copy(node)) for node in setup]
            authorizer = TrueMutant().visit(_copy(authorizer))
        names = {self.runtime, self.lease, "commits", "telemetry", "end_request", "token", "context"}
        used = {node.id for part in (*self.finalbody, *setup, authorizer)
                for node in ast.walk(part) if isinstance(node, ast.Name)}
        unknown = used - names - set(dir(builtins)) - {getattr(self.authorizer, "id", "")}
        if unknown:
            raise ExtractionError(f"{self.where}: the extracted step uses unbound names {sorted(unknown)}")
        source = ast.Module(body=[ast.FunctionDef(
            name="step",
            args=ast.arguments(posonlyargs=[], args=[ast.arg(arg=name) for name in (
                self.runtime, self.lease, "telemetry", "end_request", "dispatch", "token", "context")],
                kwonlyargs=[], kw_defaults=[], defaults=[]),
            body=[
                ast.Assign(targets=[ast.Name(id="commits", ctx=ast.Store())], value=ast.Constant(value=None)),
                *setup,
                ast.Assign(targets=[ast.Attribute(value=ast.Name(id="telemetry", ctx=ast.Load()),
                                                  attr="core_dispatch_authorizer", ctx=ast.Store())],
                           value=authorizer),
                ast.Try(body=[ast.Expr(value=ast.Call(func=ast.Name(id="dispatch", ctx=ast.Load()),
                                                      args=[], keywords=[]))],
                        handlers=[], orelse=[], finalbody=[_copy(node) for node in self.finalbody]),
            ],
            decorator_list=[], returns=None, type_params=[],
        )], type_ignores=[])
        namespace: dict = {}
        exec(compile(ast.fix_missing_locations(source), self.where, "exec"), namespace)  # noqa: S102
        return namespace["step"]


def _copy(node: ast.AST) -> ast.AST:
    return ast.parse(ast.unparse(node)).body[0] if not isinstance(node, ast.expr) else ast.parse(
        ast.unparse(node), mode="eval").body


class SyntheticRuntime:
    def __init__(self, decisions):
        self.decisions, self.calls, self.overrun = list(decisions), [], []

    def consume(self, lease):
        self.calls.append(("consume", lease))
        return COMMITS

    def revalidate(self, lease, commits):
        self.calls.append(("revalidate", lease, commits))
        if not self.decisions:
            self.overrun.append("revalidate")
            return False
        return self.decisions.pop(0)

    def finish(self, commits):
        self.calls.append(("finish", commits))
        return True

    def release(self, lease):
        self.calls.append(("release", lease))
        return True


def run_site(site: Site, decisions, mutate_true: bool = False):
    runtime = SyntheticRuntime(decisions)
    telemetry = RequestTelemetry(request_id="hamcp782-synthetic")
    sent, ended = [], []

    def dispatch():
        # The provider boundary: every Core command asks the request's
        # authorizer first, and nothing is sent once it refuses.
        for index in range(DISPATCHES):
            if not telemetry.authorize_core_dispatch():
                raise Refused(index)
            sent.append(index)

    step = site.compile(mutate_true=mutate_true)
    refused = None
    try:
        step(runtime, LEASE, telemetry, ended.append, dispatch, TOKEN, TOKEN)
    except Refused as error:
        refused = error.args[0]
    return runtime, sent, refused, ended


def all_sites() -> list[Site]:
    sites = []
    for script, pinned in SITES.items():
        found = revalidate_calls(SCRIPTS / script)
        paths = tuple(path for _, path, _ in found)
        if paths != tuple(path for path, _ in pinned):
            raise ExtractionError(f"scripts/{script}: revalidate sites {paths} != pinned {pinned}")
        sites.extend(Site(script, call, path, parents, form)
                     for (call, path, parents), (_, form) in zip(found, pinned))
    return sites


class LaneRevalidationCensusTests(unittest.TestCase):
    def test_every_script_revalidate_site_is_pinned(self):
        found = {}
        for path in sorted(SCRIPTS.rglob("*.py")):
            calls = revalidate_calls(path)
            if calls:
                found[path.relative_to(SCRIPTS).as_posix()] = tuple(name for _, name, _ in calls)
        self.assertEqual(found, {script: tuple(path for path, _ in pinned) for script, pinned in SITES.items()})
        self.assertEqual(len(SITES), SCRIPT_COUNT)
        self.assertEqual(sum(len(pinned) for pinned in SITES.values()), SITE_COUNT)

    def test_extraction_fails_loudly(self):
        # A site that loses its finish, its install or its shape is an
        # extraction failure, never a vacuous pass.
        source = (
            "async def main():\n"
            "    async def routed(runtime, lease):\n"
            "        commits = None\n"
            "        def authorize():\n"
            "            nonlocal commits\n"
            "            if commits is not None:\n"
            "                return runtime.revalidate(lease, commits)\n"
            "            commits = runtime.consume(lease)\n"
            "            return commits is not None\n"
            "        telemetry.core_dispatch_authorizer = authorize\n"
            "        try:\n"
            "            await call()\n"
            "        finally:\n"
            "            {closing}\n"
        )
        broken = {
            "no finish": "runtime.release(lease)",
            "two finishes": "runtime.finish(commits)\n        try:\n            pass\n"
                            "        finally:\n            runtime.finish(commits)",
        }
        for label, closing in broken.items():
            with self.subTest(label):
                tree = ast.parse(source.format(closing=closing))
                parents = _parents(tree)
                (call,) = [node for node in ast.walk(tree) if _is_revalidate(node)]
                with self.assertRaises(ExtractionError):
                    Site("synthetic.py", call, _function_path(call, parents), parents, "consume")
        tree = ast.parse(source.format(closing="runtime.finish(commits)").replace(
            "telemetry.core_dispatch_authorizer = authorize", "pass"))
        parents = _parents(tree)
        (call,) = [node for node in ast.walk(tree) if _is_revalidate(node)]
        with self.assertRaises(ExtractionError):
            Site("synthetic.py", call, _function_path(call, parents), parents, "consume")
        with self.assertRaises(ExtractionError):
            Site("synthetic.py", call, _function_path(call, parents), parents, "upfront")


class LaneRevalidationRefusalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sites = all_sites()
        assert len(cls.sites) == SITE_COUNT, len(cls.sites)

    def first_refused(self, site: Site) -> int:
        # A consume closure's first dispatch consumes; revalidation starts at
        # the second. An up-front lambda revalidates from the first.
        return 1 if site.form == "consume" else 0

    def assert_closed(self, site: Site, runtime: SyntheticRuntime, ended: list):
        self.assertEqual([call for call in runtime.calls if call[0] in {"finish", "release"}],
                         [("finish", COMMITS)], site.where)
        self.assertEqual(ended, [TOKEN], site.where)
        self.assertEqual(runtime.overrun, [], site.where)

    def test_a_refused_revalidation_fails_the_step_sends_nothing_and_finishes_the_commit(self):
        for site in self.sites:
            with self.subTest(site.where):
                runtime, sent, refused, ended = run_site(site, [False])
                first = self.first_refused(site)
                self.assertEqual(refused, first)
                self.assertEqual(sent, list(range(first)))
                self.assertEqual(runtime.calls.count(("revalidate", LEASE, COMMITS)), 1)
                self.assert_closed(site, runtime, ended)

    def test_an_earlier_successful_revalidation_does_not_carry_over_to_a_later_refusal(self):
        for site in self.sites:
            with self.subTest(site.where):
                runtime, sent, refused, ended = run_site(site, [True, False])
                first = self.first_refused(site)
                self.assertEqual(refused, first + 1)
                self.assertEqual(sent, list(range(first + 1)))
                self.assertEqual(runtime.calls.count(("revalidate", LEASE, COMMITS)), 2)
                self.assert_closed(site, runtime, ended)

    def test_a_true_mutant_at_each_site_is_caught(self):
        # Replacing the site's revalidate call with True lets every later
        # dispatch through: the refusal assertions above would fail.
        for site in self.sites:
            with self.subTest(site.where):
                runtime, sent, refused, ended = run_site(site, [False], mutate_true=True)
                self.assertIsNone(refused)
                self.assertEqual(sent, list(range(DISPATCHES)))
                self.assertNotIn("revalidate", [call[0] for call in runtime.calls])


if __name__ == "__main__":
    unittest.main()
