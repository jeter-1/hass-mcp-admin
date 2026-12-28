"""HAMCP-779: what the screened fields of a record inspection can hold.

The screen of ``governance/record_inspection.py`` puts a stored value aside when
the finder finds something in it.  That is only right while every writer of those
fields stores a fixed word or a code, never free text.  This module derives the
writers from the source.  A writer that is not a fixed word must stand in
``REVIEWED``, where each entry was followed back to fixed words.
"""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.governance import record_inspection  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
WRITERS = ("governance", "f3", "f3_runtime", "f3_dashboard", "f3_configuration")
TOKEN = record_inspection._TOKEN

# One recording call: the place of each screened argument.
CALLS = {
    "_record": {"event": 1, "result_status": 2, "error_code": None},
    "_record_task_event": {"event_type": 1},
    "append_event": {"event_type": 0},
    "_manual_review_task": {"reason": 1},
    "_terminalize_restart_reconciliation": {"reason": 2},
    "_fail": {"category": 0},
}
# Errors whose category is stored as the failure category of a dispatch.
ERRORS = {
    "OperationalGatewayError",
    "LifecycleGatewayError",
    "OperationalBackupProviderError",
    "NativeOperationalError",
    "OperationalLifecycleProviderError",
    "SupervisorAddonError",
    "SelfAddonIdentityError",
}
KEYS = {"manual_review_reason", "terminal_outcome", "terminal_reason"}
ATTRIBUTES = {"execution_outcome", "bundle_state", "plan_family"}

REVIEWED = {
    # The recording helpers hand their own argument on.
    "_record_task_event.event_type": {"event_type", "pre_dispatch_reasons.CHILD_PREFLIGHT_FAILED_EVENT"},
    "append_event.event_type": {"event_type"},
    # ``ErrorCode`` members, by name in ``test_a_code_is_a_member``.
    "_record.error_code": {
        "code.value", "error.value", "error_code.value", "exc.code.value",
        "failure_code.value", "outward_error.value", "root_error.value",
        # The reason a restart reconciliation ended with; see ``reason`` below.
        "reason",
        "self._operational_error_code(exc.category, dispatched=False).value",
    },
    "_manual_review_task.reason": {"PROVIDER_RESPONSE_EVIDENCE_INCONSISTENT", "reason"},
    "_terminalize_restart_reconciliation.reason": {
        "RESTART_VERIFICATION_WINDOW_EXPIRED", "terminal_reason",
    },
    "terminal_reason": {
        "RESTART_RECONCILIATION_STATE_INVALID", "RESTART_VERIFICATION_WINDOW_EXPIRED",
        # One of the two fixed words ``_restart_evidence_deadline`` returns.
        "deadline_error",
    },
    "manual_review_reason": {"reason", "self.manual_review_reason"},
    # Locals chosen between fixed words, and stored values handed on.
    "terminal_outcome": {
        "terminal_outcome", "task.terminal_outcome", "self.terminal_outcome",
        "plan.execution_outcome",
        "plan.operational.final_outcome",
    },
    "execution_outcome": {"terminal_outcome"},
    "bundle_state": {"SECOND_ACTION_PENDING_STATES[second_kind]"},
    "last_error.failure_category": {"reason", "reason['check']"},
    # A category handed on, a code of the closed native client, or the answer of
    # a function that maps every input to a fixed word.
    "category": {
        "PREDISPATCH_AUTHORITY_UNAVAILABLE", "category", "exc.category", "exc.code",
        "drift", "fetch_failure",
        "_post_status_code(status, raw, slug_bound=bool(values))",
        "_read_status_code(status, body, slug_bound=bool(values))",
        "_read_status_code(status, raw, slug_bound=True)",
    },
    "_fail.category": {
        "category", "_transport_category(exc.category)", "error_category(code)",
        "_upstream_error_category(code)",
    },
    # What the variables named above are given in the function that writes.
    "local": {
        "ENTITY_METADATA_NOT_DISPATCHED_OUTCOME", "dispatch_projection.NOT_SENT_OUTCOME",
        "_addon_update_drift(baseline, await self._native_addon_record(slug, versions=True))",
        "_transport_category(exc.category)", "exc.category", "gate.get('terminal_reason')",
        "root_error", "self._approval_requirement_error(plan, 'rollback')",
        "self._lifecycle_error_code(exc.category, dispatched=False)",
        "self._operational_error_code(exc.category, dispatched=False)",
        "self._operational_error_code(exc.category, dispatched=True)",
        "self._restart_evidence_deadline(plan, task)",
    },
}
# The changing parts of an event name; each is an enumeration's word or fixed.
PARTS = {
    "plan.operation.value", "operation.value", "trigger", "result",
    "SECOND_ACTION_EVENT_PREFIXES[ApprovalActionKind(active_action)]",
    "SECOND_ACTION_EVENT_PREFIXES[acknowledgement.kind]",
    "SECOND_ACTION_EVENT_PREFIXES[second_kind]",
}


def called(node):
    return getattr(node.func, "attr", None) or getattr(node.func, "id", None)


def leaves(node):
    """The expressions one written value can come from."""

    if isinstance(node, ast.IfExp):
        return leaves(node.body) + leaves(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [leaf for value in node.values for leaf in leaves(value)]
    return [node]


def argument(node, name, place):
    for keyword in node.keywords:
        if keyword.arg == name:
            return keyword.value
    return node.args[place] if place is not None and len(node.args) > place else None


def sources():
    names = [path for part in WRITERS for path in sorted((PACKAGE / part).rglob("*.py"))]
    names += sorted((PACKAGE / "providers").glob("*.py"))
    for path in names:
        yield path.relative_to(PACKAGE).as_posix(), scoped(ast.parse(path.read_text("utf-8")))


def scoped(tree):
    """Every node with the function it stands in."""

    waiting = [(tree, tree)]
    while waiting:
        node, scope = waiting.pop()
        yield node, scope
        inner = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else scope
        waiting.extend((child, inner) for child in ast.iter_child_nodes(node))


def assigned(scope, name):
    """What the function puts in one of its own variables."""

    for node in ast.walk(scope):
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, (ast.AnnAssign, ast.NamedExpr, ast.AugAssign))
            and node.value is not None else [])
        for target in targets:
            if isinstance(target, ast.Tuple) and any(
                getattr(item, "id", None) == name for item in target.elts
            ) or getattr(target, "id", None) == name:
                yield from leaves(node.value)


def written():
    """Every written value: (field, file, line, expression)."""

    found, scope = [], None

    def put(field, name, node, value):
        for leaf in leaves(value):
            found.append((field, name, node.lineno, leaf))
            parts = [part.value for part in getattr(leaf, "values", [])
                     if isinstance(part, ast.FormattedValue)]
            for part in [leaf, *parts]:
                held = part.value if isinstance(part, ast.Attribute) else part
                if isinstance(held, ast.Name) and scope is not None:
                    found.extend(("local", name, node.lineno, item)
                                 for item in assigned(scope, held.id))

    for name, nodes in sources():
        for node, scope in nodes:
            if isinstance(node, ast.Call):
                call = called(node)
                for field, place in CALLS.get(call, {}).items():
                    value = argument(node, field, place)
                    if value is not None:
                        put(f"{call}.{field}", name, node, value)
                if call in ERRORS:
                    put("category", name, node, argument(node, "category", 0))
                for keyword in node.keywords:
                    if keyword.arg in ATTRIBUTES:
                        put(keyword.arg, name, node, keyword.value)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    word = key.value if isinstance(key, ast.Constant) else None
                    if name == "governance/record_inspection.py":
                        continue
                    if word in KEYS:
                        put(word, name, node, value)
                    if word == "last_error" and isinstance(value, ast.Dict):
                        last_error(put, name, value)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and target.attr in ATTRIBUTES:
                        put(target.attr, name, node, node.value)
                    named = getattr(target, "id", None)
                    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
                        named = target.slice.value
                    if named == "last_error" and isinstance(node.value, ast.Dict):
                        last_error(put, name, node.value)
    return found


def last_error(put, name, value):
    for key, item in zip(value.keys, value.values):
        if isinstance(key, ast.Constant) and key.value == "failure_category":
            put("last_error.failure_category", name, value, item)


class InspectionWriterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.written = written()

    def test_every_field_has_its_writers(self):
        self.assertEqual(
            {field for field, *_ in self.written},
            {f"{call}.{field}" for call, fields in CALLS.items() for field in fields}
            | KEYS | ATTRIBUTES | {"last_error.failure_category", "category", "local"},
        )

    def test_a_fixed_word_fits_the_screen(self):
        words = [(field, name, line, leaf.value) for field, name, line, leaf in self.written
                 if isinstance(leaf, ast.Constant) and leaf.value is not None]
        self.assertGreater(len(words), 200)
        self.assertEqual([row for row in words
                          if not isinstance(row[3], str) or not TOKEN.fullmatch(row[3])], [])

    maxDiff = None

    def test_every_other_writer_was_reviewed(self):
        seen = {}
        for field, name, line, leaf in self.written:
            if isinstance(leaf, (ast.Constant, ast.JoinedStr)):
                continue
            text = ast.unparse(leaf)
            if text.startswith("ErrorCode."):
                continue
            seen.setdefault(field, {}).setdefault(text, []).append(f"{name}:{line}")
        self.assertEqual({field: set(texts) for field, texts in seen.items()}, REVIEWED, seen)

    def test_a_built_name_has_fixed_parts_only(self):
        parts = set()
        for field, _name, _line, leaf in self.written:
            if isinstance(leaf, ast.JoinedStr):
                self.assertEqual(field, "_record.event")
                parts |= {ast.unparse(part.value) for part in leaf.values
                          if isinstance(part, ast.FormattedValue)}
        self.assertEqual(parts, PARTS)

    def test_a_code_is_a_member(self):
        for field, name, line, leaf in self.written:
            text = ast.unparse(leaf)
            if text.startswith("ErrorCode."):
                with self.subTest(place=f"{name}:{line}"):
                    self.assertRegex(text, r"\AErrorCode\.[A-Z0-9_]+(\.value)?\Z")
                    self.assertTrue(TOKEN.fullmatch(ErrorCode[text.split(".")[1]].value))
        for code in ErrorCode:
            self.assertTrue(TOKEN.fullmatch(code.value), code)


if __name__ == "__main__":
    unittest.main()
