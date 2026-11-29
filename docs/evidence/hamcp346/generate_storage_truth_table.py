"""HAMCP-346 storage-helper update truth table from Core's own source.

For each of eight storage-collection helper types this asks Home Assistant
Core 2026.11.3 what a ``{type}/update`` WebSocket command stores for a fixed
set of synthetic proposals. The output is committed beside this script and
``tests/test_hamcp346_storage_helper_edits.py`` checks Engineering's
validators (``governance/resources.py``) against every row.

What is evaluated. Core registers the update command with the type's
``STORAGE_FIELDS`` as its schema (``DictStorageCollectionWebsocket(...,
STORAGE_FIELDS, STORAGE_FIELDS)``; this script checks that call by AST) and
hands the handler the schema output. The collection's ``_update_data`` then
validates again and returns the item to store. So for a proposal ``P`` the
stored item is::

    Collection._update_data({"id": X}, Schema(STORAGE_FIELDS)(P))

The envelope keys of the WebSocket message (``type``, the message ``id`` and
``{type}_id``) are built by Engineering's gateway, never by a proposal, and
are not modelled.

How. No Core module is imported or run whole. The pinned source archive is
verified by SHA-256 and read in memory; each top-level name is compiled on
demand from its own file, and an import resolves only to another pinned file,
the standard library or probatio (Core's schema library, loaded from its
SHA-256-verified wheel). Anything else stops the run. Three declared
deviations from running Core itself are recorded in the output:

- annotations are removed (they name types outside the pinned set and do not
  change schema behaviour);
- a Python 3.14 ``except A, B:`` clause is parenthesized so an older parser
  accepts the file;
- two types Core uses only in ``isinstance`` checks that a JSON value cannot
  satisfy are stand-ins (``STAND_INS``).

Each row is classed:

- ``A``: Core refuses the proposal (any exception; the class is recorded);
- ``B``: Core accepts it but stores a different item (``stored`` is recorded);
- ``C``: Core stores exactly ``{"id": X} | P``, comparing JSON types exactly
  (``true`` is not ``1``, ``1`` is not ``1.0``).

Usage:
    python -I docs/evidence/hamcp346/generate_storage_truth_table.py \
        --archive <core-92da9f154079459b9e547126f9bd9fce726de16a.tar.gz> \
        --probatio-wheel <probatio-0.13.0-py3-none-any.whl> \
        --output docs/evidence/hamcp346/storage-update-truth-table.json
"""

from __future__ import annotations

import argparse
import ast
import builtins
import hashlib
import importlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile

CORE_VERSION = "2026.11.3"
CORE_COMMIT = "92da9f154079459b9e547126f9bd9fce726de16a"
# Equal to ``archive_sha256`` in docs/evidence/hamcp315/core-sources/2026.11.3.json.
CORE_ARCHIVE_SHA256 = "907b4bcabd8eec3a51ffee8ec1352a34f9482373aa86b890eb7be0c6e627f504"
PROBATIO_VERSION = "0.13.0"
PROBATIO_WHEEL = "probatio-0.13.0-py3-none-any.whl"
PROBATIO_WHEEL_SHA256 = "b592d11c89b536fa42617c3f23fb8798aeb659da2113cc2ec1ff8759f8a34d8a"
# Core's own pin of its schema library.
PROBATIO_PIN_FILE = "homeassistant/package_constraints.txt"
PROBATIO_PIN_LINE = f"probatio=={PROBATIO_VERSION}"

SCHEMA = "hamcp346-storage-helper-update-truth-table-v1"
GENERATOR = "docs/evidence/hamcp346/generate_storage_truth_table.py"
DOMAINS = (
    "timer", "counter", "input_button", "input_select", "input_text", "input_datetime",
    "input_boolean", "input_number",
)
ITEM_ID = "synthetic_item"
PREVIOUS_MARKER = "synthetic_previous_field"

# Types Core only uses in isinstance checks that a JSON value never satisfies.
STAND_INS = (("annotatedyaml", "NodeStrClass", (str,)), ("homeassistant.helpers.template", "Template", ()))

_PEP758 = re.compile(r"^(\s*except\s+)([A-Za-z_][\w.]*(?:\s*,\s*[A-Za-z_][\w.]*)+)(\s*:.*)$")
_MISSING = object()


class Unresolved(Exception):
    """A name or module outside the pinned set."""


class _StripAnnotations(ast.NodeTransformer):
    def _function(self, node):
        self.generic_visit(node)
        node.returns = None
        arguments = node.args
        for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
                         arguments.vararg, arguments.kwarg):
            if argument is not None:
                argument.annotation = None
        return node

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        if node.value is None:
            return None
        return ast.Assign(targets=[node.target], value=node.value)


class Pinned:
    """The pinned Core source, resolved one top-level name at a time."""

    def __init__(self, sources: dict[str, bytes]):
        self.sources = sources
        self.modules: dict[str, _Module] = {}
        self.parsed: dict[str, str] = {}
        self.normalized: dict[str, list[int]] = {}
        self.stand_ins = {(source, name): type(name, bases, {}) for source, name, bases in STAND_INS}
        self.stand_ins_used: set[str] = set()

    def module(self, dotted: str) -> "_Module":
        if dotted not in self.modules:
            self.modules[dotted] = _Module(self, dotted)
        return self.modules[dotted]

    def text(self, path: str) -> str:
        raw = self.sources[path]
        self.parsed[path] = hashlib.sha256(raw).hexdigest()
        lines = raw.decode("utf-8").split("\n")
        for index, line in enumerate(lines):
            match = _PEP758.match(line)
            if match:
                lines[index] = f"{match.group(1)}({match.group(2)}){match.group(3)}"
                self.normalized.setdefault(path, []).append(index + 1)
        return "\n".join(lines)

    def import_module(self, dotted: str):
        top = dotted.split(".")[0]
        if top == "probatio" or top in sys.stdlib_module_names:
            return importlib.import_module(dotted)
        if top == "homeassistant":
            return self.module(dotted)
        raise Unresolved(f"import outside the pinned set: {dotted}")

    def import_from(self, source: str, name: str):
        if (source, name) in self.stand_ins:
            self.stand_ins_used.add(f"{source}.{name}")
            return self.stand_ins[(source, name)]
        top = source.split(".")[0]
        if top == "probatio" or top in sys.stdlib_module_names:
            return getattr(importlib.import_module(source), name)
        if top == "homeassistant":
            try:
                return self.module(f"{source}.{name}")
            except Unresolved:
                return self.module(source).get(name)
        raise Unresolved(f"import outside the pinned set: {source}.{name}")


class _Module:
    def __init__(self, pinned: Pinned, dotted: str):
        self.pinned = pinned
        self.dotted = dotted
        base = dotted.replace(".", "/")
        if f"{base}.py" in pinned.sources:
            self.path, self.package = f"{base}.py", dotted.rpartition(".")[0]
        elif f"{base}/__init__.py" in pinned.sources:
            self.path, self.package = f"{base}/__init__.py", dotted
        else:
            raise Unresolved(f"module not pinned: {dotted}")
        self.tree = ast.fix_missing_locations(_StripAnnotations().visit(ast.parse(pinned.text(self.path))))
        self.namespace: dict = {"__name__": dotted, "__builtins__": builtins}
        self.definitions: dict[str, ast.stmt] = {}
        self.pending: set[str] = set()
        for node in self.tree.body:
            for name in _bound_names(node):
                self.definitions.setdefault(name, node)

    def __getattr__(self, name: str):
        try:
            return self.get(name)
        except Unresolved as exc:
            raise AttributeError(str(exc)) from exc

    def get(self, name: str):
        if name in self.namespace:
            return self.namespace[name]
        node = self.definitions.get(name)
        if node is None:
            raise Unresolved(f"{self.dotted}.{name} is not defined")
        if name in self.pending:
            return _MISSING
        self.pending.add(name)
        try:
            self._run(node, name)
        finally:
            self.pending.discard(name)
        return self.namespace[name]

    def resolve_free_names(self, node: ast.AST, skip: ast.stmt | None = None) -> None:
        names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)}
        for name in sorted(names):
            if name in self.namespace or hasattr(builtins, name) or name not in self.definitions:
                continue
            if self.definitions[name] is skip:
                continue
            self.get(name)

    def _run(self, node: ast.stmt, wanted: str) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound == wanted:
                    target = alias.name if alias.asname else alias.name.split(".")[0]
                    self.namespace[bound] = self.pinned.import_module(target)
            return
        if isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                parts = self.package.split(".")
                parts = parts[: len(parts) - (node.level - 1)]
                source = ".".join(parts + ([source] if source else []))
            for alias in node.names:
                if (alias.asname or alias.name) == wanted:
                    self.namespace[wanted] = self.pinned.import_from(source, alias.name)
            return
        self.resolve_free_names(node, skip=node)
        code = compile(ast.Module(body=[node], type_ignores=[]), self.path, "exec")
        exec(code, self.namespace)  # noqa: S102 - hash-verified pinned source only


def _bound_names(node: ast.stmt) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [target.id for target in node.targets if isinstance(target, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return [node.target.id]
    if isinstance(node, ast.Import):
        return [alias.asname or alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [alias.asname or alias.name for alias in node.names]
    return []


def _registers_storage_fields_as_update_schema(module: _Module) -> bool:
    """``DictStorageCollectionWebsocket(collection, api, model, create, update)`` with both schemas ``STORAGE_FIELDS``."""

    calls = [
        node for node in ast.walk(module.tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "DictStorageCollectionWebsocket"
    ]
    return len(calls) == 1 and not calls[0].keywords and len(calls[0].args) == 5 and all(
        isinstance(argument, ast.Name) and argument.id == "STORAGE_FIELDS" for argument in calls[0].args[3:]
    )


def _collection(module: _Module):
    """An instance carrying only the storage collection's ``_update_data`` and class-level constants."""

    classes = [
        node for node in module.tree.body
        if isinstance(node, ast.ClassDef)
        and any(isinstance(item, ast.AsyncFunctionDef) and item.name == "_update_data" for item in node.body)
    ]
    if len(classes) != 1:
        raise Unresolved(f"{module.dotted}: expected one storage collection class, found {len(classes)}")
    body = [
        item for item in classes[0].body
        if isinstance(item, ast.Assign) or (isinstance(item, ast.AsyncFunctionDef) and item.name == "_update_data")
    ]
    for item in body:
        if isinstance(item, ast.AsyncFunctionDef):
            item.decorator_list = []
    shell = ast.ClassDef(name="_PinnedCollection", bases=[], keywords=[], body=body, decorator_list=[],
                         type_params=[])
    module.resolve_free_names(shell)
    wrapper = ast.fix_missing_locations(ast.Module(body=[shell], type_ignores=[]))
    exec(compile(wrapper, module.path, "exec"), module.namespace)  # noqa: S102 - hash-verified pinned source only
    return module.namespace["_PinnedCollection"]()


def _finish(coroutine):
    """Run a coroutine that never suspends (``_update_data`` awaits nothing)."""

    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    coroutine.close()
    raise Unresolved("_update_data suspended")


def same(left, right) -> bool:
    """Equal with JSON types compared exactly: ``True`` is not ``1`` and ``1`` is not ``1.0``."""

    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same(a, b) for a, b in zip(left, right))
    return left == right


class Referee:
    def __init__(self, pinned: Pinned, probatio, domain: str):
        module = pinned.module(f"homeassistant.components.{domain}")
        if not _registers_storage_fields_as_update_schema(module):
            raise SystemExit(f"{domain}: the update command is not registered with STORAGE_FIELDS")
        self.update_schema = probatio.Schema(module.get("STORAGE_FIELDS"))
        self.collection = _collection(module)

    def store(self, proposal: dict, current: dict):
        """Core's stored item as it is written to storage, or the refusing exception's class name."""

        try:
            stored = _finish(self.collection._update_data(dict(current), self.update_schema(json.loads(json.dumps(proposal)))))
        except Exception as exc:  # noqa: BLE001 - any raise is a Core refusal; the class is recorded
            return None, type(exc).__name__
        try:
            return json.loads(json.dumps(stored, allow_nan=False)), None
        except (TypeError, ValueError):
            return _MISSING, None

    def judge(self, proposal: dict) -> dict:
        stored, error = self.store(proposal, {"id": ITEM_ID})
        if error is not None:
            return {"class": "A", "error": error}
        if stored is _MISSING:
            return {"class": "B", "stored_not_json": True}
        if same(stored, {"id": ITEM_ID} | proposal):
            return {"class": "C"}
        return {"class": "B", "stored": stored}

    def replaces_whole_item(self, proposal: dict) -> bool:
        stored, error = self.store(proposal, {"id": ITEM_ID, PREVIOUS_MARKER: "previous"})
        return error is None and stored is not _MISSING and same(stored, {"id": ITEM_ID} | proposal)


# --- Fixed synthetic proposals -------------------------------------------------

# One valid item per type with every storage field present, in the form Core stores.
FULL = {
    "timer": {"name": "Synthetic timer", "icon": "mdi:timer", "duration": "0:05:00", "restore": False},
    "counter": {"name": "Synthetic counter", "icon": "mdi:counter", "initial": 2, "minimum": 0, "maximum": 10,
                "restore": True, "step": 1},
    "input_button": {"name": "Synthetic button", "icon": "mdi:gesture-tap"},
    "input_select": {"name": "Synthetic select", "icon": "mdi:menu", "options": ["alpha", "beta", "gamma"],
                     "initial": "beta"},
    "input_text": {"name": "Synthetic text", "icon": "mdi:text", "min": 0, "max": 20, "initial": "synthetic",
                   "unit_of_measurement": "u", "pattern": "[a-z]*", "mode": "text"},
    "input_datetime": {"name": "Synthetic datetime", "icon": "mdi:calendar", "has_date": True, "has_time": True,
                       "initial": "2026-01-02 03:04:05"},
    "input_boolean": {"name": "Synthetic boolean", "icon": "mdi:toggle-switch", "initial": True},
    "input_number": {"name": "Synthetic number", "icon": "mdi:numeric", "min": 0.0, "max": 10.0, "initial": 5.0,
                     "step": 1.0, "unit_of_measurement": "u", "mode": "slider"},
}

# Tried for every field of every type.
UNIVERSAL = (
    None, True, False, 0, 1, -1, 2, 255, 256, 0.0, 1.0, 1.5, "", " ", "s", "1", "true", "on", "mdi:synthetic",
    ":", [], ["s"], ["s", "s"], [1], {}, {"s": 1},
)
_TEXT = ("s" * 255, "s" * 256, "s\n", " s ", "S", "\u00e9")
_INTEGER = (
    3, 20, 21, 100, 254, 9007199254740991, 9007199254740992, -9007199254740991, -9007199254740992,
    10 ** 30, 1000.0, "0x10", " 1", "1_0",
)
_FLOAT = (0.5, 5, 5.0, 10, 1e-9, 1e-10, 1e308, -5.0, "5", "5.0")
_BOOLEAN = ("yes", "off", "enable", "True", "FALSE", 2)
EXTRA = {
    "text": _TEXT,
    "icon": ("mdi:" + "s" * 251, "mdi:" + "s" * 252, "a:b:c", " : ", "mdi:", ":s", "MDI:S", "s:\n"),
    "boolean": _BOOLEAN,
    "integer": _INTEGER,
    "float": _FLOAT,
    "duration": (
        "0:00:00", "0:05:00", "1:00:00", "10:00:00", "23:59:59", "24:00:00", "99999:59:59", "100000:00:00",
        "23999999999:59:59", "24000000000:00:00", "00:05:00", "01:00:00", "0:5:0", "0:05", "5", 300, 300.0, "300",
        "+0:05:00", "-0:05:00", "-0:00:00", "0:05:60", "0:60:00", "0:59:59", "0:05:00.5", "0:05:00.0", "0:05:00 ",
        " 0:05:00", "0:05:00\n", "\u0663:05:00", "0:\u0660\u0665:00", "1_0:00:00", "0:0_5:00", "0:05:1e1",
        "0:05:nan", "0:05:inf", "0:05:0x1", "0:05:00:00", "0::00", "::", "0:05:", ":05:00", {"minutes": 5},
        {"hours": 0, "minutes": 5, "seconds": 0},
    ),
    "options": (
        ["alpha"], ["alpha", "beta"], ["beta", "alpha"], ["alpha", "alpha"], ["alpha", "Alpha"], ["alpha", ""],
        ["", " "], [""], ["alpha", 1], ["1", 1], ["alpha", None], ["alpha", True], ["alpha", ["beta"]],
        ["alpha", {"s": 1}], "alpha", [["alpha"]], ["s" * 256], ["alpha", " alpha"],
    ),
    "text_mode": ("text", "password", "Text", "box", "slider"),
    "number_mode": ("box", "slider", "Box", "text", "password"),
    "pattern": (*_TEXT, "[", "(?P<s>", "[a-z]+", "(", "*"),
    "datetime_initial": (
        *_TEXT, "2026-01-02", "03:04:05", "2026-01-02 03:04:05", "2026-01-02T03:04:05", "2026-02-30",
        "24:00:00", "synthetic",
    ),
    "device_class": ("temperature", "Temperature", "TEMPERATURE", "synthetic_class", "enum", " temperature"),
}
KINDS = {
    "timer": {"name": "text", "icon": "icon", "duration": "duration", "restore": "boolean"},
    "counter": {"name": "text", "icon": "icon", "initial": "integer", "minimum": "integer", "maximum": "integer",
                "restore": "boolean", "step": "integer"},
    "input_button": {"name": "text", "icon": "icon"},
    "input_select": {"name": "text", "icon": "icon", "options": "options", "initial": "text"},
    "input_text": {"name": "text", "icon": "icon", "min": "integer", "max": "integer", "initial": "text",
                   "unit_of_measurement": "text", "pattern": "pattern", "mode": "text_mode"},
    "input_datetime": {"name": "text", "icon": "icon", "has_date": "boolean", "has_time": "boolean",
                       "initial": "datetime_initial"},
    "input_boolean": {"name": "text", "icon": "icon", "initial": "boolean"},
    "input_number": {"name": "text", "icon": "icon", "min": "float", "max": "float", "initial": "float",
                     "step": "float", "unit_of_measurement": "text", "mode": "number_mode",
                     "device_class": "device_class"},
}
# Fields left out of the base item while one field varies, so a cross-field
# rule on another field does not hide the varied field's own rule.
VARY_WITHOUT = {
    ("input_select", "options"): ("initial",),
    ("input_select", "initial"): (),
    ("input_text", "min"): ("initial",),
    ("input_text", "max"): ("initial",),
    ("input_number", "min"): ("initial",),
    ("input_number", "max"): ("initial",),
    ("input_number", "step"): ("initial",),
    ("input_number", "device_class"): ("unit_of_measurement",),
}


def _without(item: dict, *fields: str) -> dict:
    return {key: value for key, value in item.items() if key not in fields}


def _cross(domain: str, device_class_units: dict) -> list[dict]:
    """Proposals that exercise a rule reading more than one field."""

    full = FULL[domain]
    rows: list[dict] = []
    if domain == "counter":
        for minimum in (None, 0, 5):
            for maximum in (None, 0, 5):
                for initial in (-1, 0, 5, 9):
                    rows.append(full | {"minimum": minimum, "maximum": maximum, "initial": initial})
        rows += [full | {"minimum": 5, "maximum": 0, "initial": 3, "step": step} for step in (0, 1, 2)]
    elif domain == "input_select":
        base = _without(full, "initial")
        rows += [
            base | {"options": ["alpha", "beta"], "initial": "alpha"},
            base | {"options": ["alpha", "beta"], "initial": "gamma"},
            base | {"options": ["alpha", "beta"], "initial": "Alpha"},
            base | {"options": ["alpha", "beta"], "initial": ""},
            base | {"options": ["alpha", ""], "initial": ""},
            base | {"options": ["alpha", "beta"], "initial": None},
            base | {"options": ["alpha", "beta"], "initial": "alpha "},
            base | {"options": ["1", "2"], "initial": 1},
        ]
    elif domain == "input_text":
        base = _without(full, "initial")
        for minimum in (0, 1, 5, 255):
            for maximum in (1, 5, 255):
                rows.append(base | {"min": minimum, "max": maximum})
                for initial in ("", "s", "s" * 5, "s" * 6, "s" * 255, "s" * 256):
                    rows.append(base | {"min": minimum, "max": maximum, "initial": initial})
        rows.append(base | {"min": 0, "max": 0})
        rows.append(base | {"min": 0, "max": 2, "initial": "\u00e9\u00e9"})
        rows.append(base | {"min": 0, "max": 2, "initial": "\u00e9\u00e9\u00e9"})
    elif domain == "input_datetime":
        base = _without(full, "initial")
        for has_date in (True, False):
            for has_time in (True, False):
                flags = {"has_date": has_date, "has_time": has_time}
                rows.append(base | flags)
                for initial in ("", "2026-01-02", "03:04:05", "2026-01-02 03:04:05", "2026-02-30", "synthetic"):
                    rows.append(base | flags | {"initial": initial})
    elif domain == "input_number":
        base = _without(full, "initial")
        for minimum, maximum in ((0.0, 10.0), (10.0, 0.0), (5.0, 5.0), (0, 10)):
            rows.append(base | {"min": minimum, "max": maximum})
            for initial in (-1.0, 0.0, 5.0, 10.0, 11.0, 5):
                rows.append(base | {"min": minimum, "max": maximum, "initial": initial})
        rows += [base | {"step": step} for step in (1e-10, 1e-9, 0.0, -1.0, 10.0, 20.0)]
        unitless = _without(full, "unit_of_measurement")
        for device_class, units in device_class_units.items():
            rows.append(unitless | {"device_class": device_class})
            rows.append(full | {"device_class": device_class})  # the synthetic unit "u"
            for unit in [unit for unit in (units or []) if unit is not None][:2]:
                rows.append(unitless | {"device_class": device_class, "unit_of_measurement": unit})
        rows.append(unitless | {"device_class": "synthetic_class"})
        rows.append(unitless | {"device_class": None})
        # Core lower-cases a class before it stores it.
        for device_class, units in device_class_units.items():
            if units is None or None in units:
                rows.append(unitless | {"device_class": device_class.upper()})
                rows.append(unitless | {"device_class": device_class.capitalize()})
    return rows


def proposals(domain: str, device_class_units: dict) -> list[tuple[str, dict]]:
    full = FULL[domain]
    rows: list[tuple[str, dict]] = [("full", dict(full)), ("name_only", {"name": full["name"]}), ("empty", {})]
    rows += [(f"omit/{field}", _without(full, field)) for field in full]
    rows.append(("unknown_field", full | {"synthetic_unknown": 1}))
    for field, kind in KINDS[domain].items():
        base = _without(full, *VARY_WITHOUT.get((domain, field), ()))
        for index, value in enumerate((*UNIVERSAL, *EXTRA[kind])):
            rows.append((f"set/{field}/{index}", base | {field: value}))
    rows += [(f"cross/{index}", proposal) for index, proposal in enumerate(_cross(domain, device_class_units))]
    return rows


# --- Inputs ---------------------------------------------------------------------


def read_archive(path: Path) -> dict[str, bytes]:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != CORE_ARCHIVE_SHA256:
        raise SystemExit(f"Core archive sha256 {digest} is not the pinned {CORE_ARCHIVE_SHA256}")
    sources: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for member in archive:
            _, _, relative = member.name.partition("/")
            if not member.isfile() or not relative.startswith("homeassistant/"):
                continue
            if relative.endswith(".py") or relative == PROBATIO_PIN_FILE:
                sources[relative] = archive.extractfile(member).read()
    if PROBATIO_PIN_LINE not in sources.get(PROBATIO_PIN_FILE, b"").decode("utf-8").splitlines():
        raise SystemExit(f"{PROBATIO_PIN_FILE} does not pin {PROBATIO_PIN_LINE}")
    return sources


def load_probatio(wheel: Path):
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest != PROBATIO_WHEEL_SHA256:
        raise SystemExit(f"probatio wheel sha256 {digest} is not the pinned {PROBATIO_WHEEL_SHA256}")
    sys.path.insert(0, str(wheel.resolve()))
    module = importlib.import_module("probatio")
    if not str(getattr(module, "__file__", "")).startswith(str(wheel.resolve())):
        raise SystemExit("probatio was not loaded from the verified wheel")
    return module


def number_device_class_units(pinned: Pinned) -> dict:
    """Core's number device classes, each with its allowed units or ``None`` when Core has no unit rule."""

    constants = pinned.module("homeassistant.components.number.const")
    units = constants.get("DEVICE_CLASS_UNITS")
    table = {}
    for member in constants.get("NumberDeviceClass"):
        allowed = units.get(member)
        table[str(member.value)] = None if allowed is None else sorted(
            (None if unit is None else str(unit) for unit in allowed), key=lambda unit: (unit is not None, unit or "")
        )
    return dict(sorted(table.items()))


def build(archive: Path, wheel: Path) -> dict:
    sources = read_archive(archive)
    probatio = load_probatio(wheel)
    pinned = Pinned(sources)
    device_class_units = number_device_class_units(pinned)
    rows = []
    replaces = {}
    for domain in DOMAINS:
        referee = Referee(pinned, probatio, domain)
        replaces[domain] = referee.replaces_whole_item(FULL[domain])
        if not replaces[domain]:
            raise SystemExit(f"{domain}: an update did not replace the whole stored item")
        for label, proposal in proposals(domain, device_class_units):
            rows.append({"id": f"{domain}/{label}", "type": domain, "proposal": proposal} | referee.judge(proposal))
    return {
        "schema": SCHEMA,
        "provenance": {
            "core_version": CORE_VERSION,
            "core_commit": CORE_COMMIT,
            "core_archive_sha256": CORE_ARCHIVE_SHA256,
            "probatio_version": PROBATIO_VERSION,
            "probatio_wheel": PROBATIO_WHEEL,
            "probatio_wheel_sha256": PROBATIO_WHEEL_SHA256,
            "probatio_pinned_by": PROBATIO_PIN_FILE,
            "generator": GENERATOR,
            "model": "stored = Collection._update_data({'id': X}, Schema(STORAGE_FIELDS)(proposal)), as JSON",
            "not_modelled": "the WebSocket envelope keys type, id and {type}_id; a running Core",
            "update_schema_is_storage_fields": {domain: True for domain in DOMAINS},
            "update_replaces_whole_item": replaces,
            "deviations": {
                "annotations_removed": True,
                "python_3_14_except_parenthesized": dict(sorted(pinned.normalized.items())),
                "stand_in_types_used": sorted(pinned.stand_ins_used),
            },
            "source_files_parsed": dict(sorted(pinned.parsed.items())),
        },
        "generated_with": {"python": ".".join(str(part) for part in sys.version_info[:3])},
        "classes": {
            "A": "Core refuses the proposal",
            "B": "Core accepts the proposal and stores a different item",
            "C": "Core stores exactly the proposal, with its id",
        },
        "item_id": ITEM_ID,
        "number_device_class_units": device_class_units,
        "rows": rows,
    }


def render(document: dict) -> str:
    """One row per line, so a changed row is one changed line."""

    head = json.dumps({key: value for key, value in document.items() if key != "rows"}, indent=1)
    rows = ",\n".join("  " + json.dumps(row, separators=(",", ":")) for row in document["rows"])
    return head[:-2] + ',\n "rows": [\n' + rows + "\n ]\n}\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--probatio-wheel", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    arguments.output.write_text(render(build(arguments.archive, arguments.probatio_wheel)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
