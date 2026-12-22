"""Deterministic event-loop turn accounting for cooperative code (HAMCP-784).

A wall-clock or thread-CPU gap bound measures the host as much as the code.
This helper counts what the code itself does between turns instead. While a
``LoopTurns`` is active, every asyncio callback (``Handle._run``) starts a new
turn, and ``sys.monitoring`` records each LINE event of the chosen modules'
functions against ``(turn, frame)``. The counts are exact and repeatable on
any host, so the bounds need no allowance.

``yield_sites`` finds every cooperative yield in a module: a bare ``yield``
statement or ``await asyncio.sleep(0)``. ``check`` applies one rule per kind:

- batch: the yield sits in ``if <i> % N == 0:`` at the top of a ``for`` body.
  The statement after that guard runs at most N times per turn and frame, and
  never in the same turn and frame as the statement before the loop.
- step: the yield is a statement of a loop body. Its own line runs at most
  once per turn and frame, so each pass through the loop gives up the turn.
- split: the yield sits between two straight-line statements. The statement
  after it never runs in the same turn and frame as the statement before it,
  or as the yield line itself. The second half matters when the statement
  before is an ``await``: its LINE event fires once, before the callee yields,
  so only the yield line shares a turn with the next statement when the yield
  stops giving up the turn. A split site whose statement before never ran is
  a violation.

Two helpers cover what a turn count cannot see. ``SleepGuard`` records a
``time.sleep`` on the loop thread, a blocking wait that runs no line.
``OffLoop`` records the thread of every function an async worker runs, for
code that keeps its heavy work off the loop in an async worker.

A generator's yield only returns to its driver; the driver's
``await asyncio.sleep(0)`` (a step site) gives the turn to the loop. Counting
per turn therefore holds the generator and its driver to the bounds together.
"""

from __future__ import annotations

import ast
import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass
import gc
from pathlib import Path
import sys
import threading
import time
import types


@dataclass(frozen=True)
class Site:
    kind: str
    function: str
    line: int
    measured: int | None
    before: int | None
    bound: int | None


def _is_yield(stmt):
    if not isinstance(stmt, ast.Expr):
        return False
    value = stmt.value
    if isinstance(value, ast.Yield):
        return value.value is None
    return isinstance(value, ast.Await) and ast.unparse(value.value) == "asyncio.sleep(0)"


def _modulus(test):
    if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.left, ast.BinOp) and isinstance(test.left.op, ast.Mod)
            and isinstance(test.left.right, ast.Constant) and type(test.left.right.value) is int
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == 0):
        return test.left.right.value
    return None


def yield_sites(path):
    """Every cooperative yield in the module at ``path``, classified."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    # stmt -> (owner node, field, block, function qualname)
    where = {}

    def visit(node, qualname):
        for field in ("body", "orelse", "finalbody", "handlers"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for stmt in block:
                where[stmt] = (node, field, block, qualname)
                inner = qualname
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inner = f"{qualname}.{stmt.name}" if qualname else stmt.name
                visit(stmt, inner)

    visit(tree, "")
    found = []
    for stmt, (node, field, block, qualname) in where.items():
        if not _is_yield(stmt):
            continue
        index = block.index(stmt)
        modulus = _modulus(node.test) if isinstance(node, ast.If) and field == "body" else None
        loop = where.get(node, (None,))[0] if modulus else None
        if modulus and isinstance(loop, ast.For) and loop.body[0] is node and len(loop.body) > 1:
            outer = where[loop][2]
            position = outer.index(loop)
            found.append(Site("batch", qualname, stmt.lineno, loop.body[1].lineno,
                              outer[position - 1].lineno if position else None, modulus))
        elif isinstance(node, (ast.For, ast.While)) and field == "body":
            found.append(Site("step", qualname, stmt.lineno, stmt.lineno, None, 1))
        else:
            found.append(Site("split", qualname, stmt.lineno,
                              block[index + 1].lineno if index + 1 < len(block) else None,
                              block[index - 1].lineno if index else None, None))
    return sorted(found, key=lambda site: site.line)


def _code_objects(modules):
    """Every code object a live function of ``modules`` can run.

    The functions are found among all live objects, not by walking module
    attributes, so descriptors, decorated functions, nested classes and
    lambdas held in containers are all counted. A code object from another
    file (a decorator's wrapper, a generated dataclass method) is left out.
    """
    files = {Path(module.__file__).resolve() for module in modules}
    ours, out, seen = {}, [], set()

    def walk(code):
        if id(code) in seen:
            return
        seen.add(id(code))
        out.append(code)
        for const in code.co_consts:
            if isinstance(const, types.CodeType):
                walk(const)

    for value in gc.get_objects():
        if type(value) is types.FunctionType:
            code = value.__code__
            mine = ours.get(code.co_filename)
            if mine is None:
                mine = ours[code.co_filename] = Path(code.co_filename).resolve() in files
            if mine:
                walk(code)
    return out


class LoopTurns:
    """Count LINE events per (asyncio callback, frame) for the given modules."""

    def __init__(self, *modules, lines=None):
        """``lines`` maps a module to the line numbers to count; other lines are disabled."""
        self.modules = modules
        self.files = {Path(m.__file__).resolve(): m for m in modules}
        self.lines = None if lines is None else {
            str(Path(m.__file__).resolve()): frozenset(wanted) for m, wanted in lines.items()}
        self.hits = defaultdict(Counter)
        # Sequence number of the first and the last hit per (turn, frame).
        self.first = defaultdict(dict)
        self.last = defaultdict(dict)
        self.sequence = 0
        self.turns = 0
        self._frames = []
        self._paths = {}
        self._tool = None
        self._codes = []
        self._thread = None
        self._original_run = None

    def _on_line(self, code, line):
        # Monitoring fires on every thread; turns belong to the loop thread.
        if threading.get_ident() != self._thread:
            return None
        path = self._paths.get(code.co_filename)
        if path is None:
            path = self._paths[code.co_filename] = str(Path(code.co_filename).resolve())
        if self.lines is not None and line not in self.lines.get(path, ()):
            # Stops this tool's LINE event at this location until __exit__.
            return sys.monitoring.DISABLE
        frame = sys._getframe(1)
        frames = self._frames
        for position, seen in enumerate(frames):
            if seen is frame:
                break
        else:
            # Held for the rest of the turn so a frame id cannot be reused
            # by another frame inside the same turn.
            frames.append(frame)
            position = len(frames) - 1
        qualname = code.co_qualname.replace(".<locals>", "")
        key = (path, qualname, line)
        slot = (self.turns, position)
        self.sequence += 1
        self.hits[key][slot] += 1
        self.first[key].setdefault(slot, self.sequence)
        self.last[key][slot] = self.sequence
        return None

    def __enter__(self):
        monitoring = sys.monitoring
        free = [tool for tool in range(6) if monitoring.get_tool(tool) is None]
        if not free:
            raise RuntimeError("no free sys.monitoring tool id")
        self._tool = free[-1]
        monitoring.use_tool_id(self._tool, "hamcp784-loop-turns")
        try:
            self._thread = threading.get_ident()
            monitoring.register_callback(self._tool, monitoring.events.LINE, self._on_line)
            self._codes = _code_objects(self.modules)
            for code in self._codes:
                monitoring.set_local_events(self._tool, code, monitoring.events.LINE)
        except BaseException:
            self._release()
            raise
        self._original_run = original = asyncio.events.Handle._run
        turns = self

        def run(handle):
            turns.turns += 1
            turns._frames.clear()
            return original(handle)

        asyncio.events.Handle._run = run
        return self

    def __exit__(self, *exc):
        asyncio.events.Handle._run = self._original_run
        self._release()
        return False

    def _release(self):
        monitoring = sys.monitoring
        for code in self._codes:
            monitoring.set_local_events(self._tool, code, 0)
        monitoring.register_callback(self._tool, monitoring.events.LINE, None)
        if self.lines is not None:
            # Re-arm the locations DISABLE switched off so a later user of the
            # same tool id starts clean (other tools tolerate a restart).
            monitoring.restart_events()
        monitoring.free_tool_id(self._tool)
        self._frames.clear()

    def _key(self, module, function, line):
        return (str(Path(module.__file__).resolve()), function, line)

    def counts(self, module, function, line):
        return self.hits[self._key(module, function, line)]

    def entered_without_yield(self, module, function, before, measured):
        """(turn, frame) slots where ``measured`` ran after ``before`` in the same turn.

        A measured hit earlier in the slot is the tail of the previous loop entry and
        is allowed; a measured hit after the entry line means the entry did not yield.
        """
        first = self.first[self._key(module, function, before)]
        last = self.last[self._key(module, function, measured)]
        return sorted(slot for slot, seq in first.items() if last.get(slot, 0) > seq)


def check(turns, module, site):
    """Return (largest per-turn count or shared-turn count, violation text or None)."""
    measured = turns.counts(module, site.function, site.measured) if site.measured else Counter()
    name = f"{Path(module.__file__).name}:{site.line} {site.function} ({site.kind})"
    if not measured:
        return 0, f"{name}: line {site.measured} never ran; the fixture does not reach this yield"
    if site.kind in ("batch", "step"):
        largest = max(measured.values())
        if largest > site.bound:
            return largest, (f"{name}: line {site.measured} ran {largest} times in one loop turn;"
                             f" the yield allows at most {site.bound}")
        if site.before is not None:
            shared = turns.entered_without_yield(module, site.function, site.before, site.measured)
            if shared:
                return largest, (f"{name}: line {site.before} and line {site.measured} ran in the same"
                                 f" loop turn {len(shared)} time(s); the loop entry did not yield")
        return largest, None
    before = turns.counts(module, site.function, site.before) if site.before else Counter()
    if not before:
        return 0, f"{name}: the statement before the yield (line {site.before}) never ran"
    if not turns.counts(module, site.function, site.line):
        return 0, f"{name}: the yield line {site.line} never ran"
    for line in (site.before, site.line):
        shared = set(turns.counts(module, site.function, line)) & set(measured)
        if shared:
            return len(shared), (f"{name}: lines {line} and {site.measured} ran in the same loop"
                                 f" turn {len(shared)} time(s); the yield between them did not yield")
    return 0, None


def function_lines(path):
    """``qualname -> def line`` for every function in the module at ``path``."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    out = {}

    def visit(node, qualname):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{qualname}.{child.name}" if qualname else child.name
                if not isinstance(child, ast.ClassDef):
                    out[inner] = child.lineno
                visit(child, inner)

    visit(tree, "")
    return out


def relative(path, sites):
    """Sites as ``(kind, function, bound, line, measured, before)`` with lines relative to the def."""
    lines = function_lines(path)

    def offset(site, value):
        return None if value is None else value - lines[site.function]

    return [(site.kind, site.function, site.bound, offset(site, site.line),
             offset(site, site.measured), offset(site, site.before)) for site in sites]


def absolute(path, entries):
    """Committed relative entries back to ``Site`` objects for the current source."""
    lines = function_lines(path)
    out = []
    for kind, function, bound, line, measured, before in entries:
        base = lines[function]
        out.append(Site(kind, function, base + line, None if measured is None else base + measured,
                        None if before is None else base + before, bound))
    return out


class SleepGuard:
    """Record ``time.sleep`` calls made on the loop thread; always restored."""

    def __init__(self):
        self.calls = []
        self._thread = None
        self._original = None

    def __enter__(self):
        self._thread = threading.get_ident()
        self._original = original = time.sleep
        guard = self

        def sleep(seconds):
            if threading.get_ident() == guard._thread:
                guard.calls.append(seconds)
            return original(seconds)

        time.sleep = sleep
        return self

    def __exit__(self, *exc):
        time.sleep = self._original
        return False


def _name(function):
    target = getattr(function, "func", function)
    return getattr(target, "__qualname__", None) or type(target).__qualname__


class OffLoop:
    """Record the thread every function passed to ``owner.<attribute>`` runs on.

    The worker keeps its own body; each function it is given is wrapped to
    note its qualified name and thread before it runs. ``calls`` counts the
    functions, and ``on_loop`` names the ones that ran on the loop thread.
    """

    def __init__(self, owner, attribute="worker"):
        self.owner, self.attribute = owner, attribute
        self.calls = Counter()
        self.threads = defaultdict(set)
        self.loop_thread = None
        self._original = None

    def __enter__(self):
        self.loop_thread = threading.get_ident()
        self._original = original = getattr(self.owner, self.attribute)
        record = self

        async def worker(function, *args, **kwargs):
            name = _name(function)

            def run(*inner_args, **inner_kwargs):
                record.calls[name] += 1
                record.threads[name].add(threading.get_ident())
                return function(*inner_args, **inner_kwargs)

            return await original(run, *args, **kwargs)

        setattr(self.owner, self.attribute, worker)
        return self

    def __exit__(self, *exc):
        setattr(self.owner, self.attribute, self._original)
        return False

    def on_loop(self):
        return sorted(name for name, threads in self.threads.items() if self.loop_thread in threads)
