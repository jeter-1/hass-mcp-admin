"""HAMCP-612 (E021): the readback verifier admits a deeper action tree.

A reported automation nested ``if > then > if > then > parallel > sequence >
if > then > action``.  The verifier counted every ``then``/``else``/``choose``
sequence/``repeat`` sequence/``parallel`` list/``sequence`` wrapper as one
level and refused anything past four, so the body was refused before dispatch
with ``automation_verifier_unsupported_automation_action_sequence``.

``reported_shape`` is a synthetic replica of that nesting: the same keys,
nesting and step kinds; entity ids and names are synthetic.  No household
configuration is committed.

The limit is a closed constant, not a guess at recursion safety: every level
is checked before the verifier descends, so the recursion is bounded by
``MAX_AUTOMATION_ACTION_DEPTH`` whatever the input.  Unknown keys, unknown
action families and malformed containers stay refused at every depth, and the
readback comparison stays exact.
"""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance import normalize
from ha_mcp_engineering.governance.normalize import (
    automation_verification_detail_code,
    automation_verification_location_codes,
    normalize_automation_for_verification,
)
from ha_mcp_engineering.governance.resources import compare_resource_verification

SEQUENCE_RULE = "automation_verifier_unsupported_automation_action_sequence"
LIMIT = 8

LEAF = {
    "action": "light.turn_on",
    "target": {"entity_id": "light.synthetic_porch"},
    "data": {"brightness_pct": 40},
}


def condition():
    return [
        {
            "condition": "state",
            "entity_id": "input_boolean.synthetic_guard",
            "state": "on",
        }
    ]


def step_then(inner):
    return {"if": condition(), "then": inner}


def step_else(inner):
    return {"if": condition(), "then": [], "else": inner}


def step_choose(inner):
    return {"choose": [{"conditions": condition(), "sequence": inner}]}


def step_default(inner):
    return {"choose": [], "default": inner}


def step_repeat(inner):
    return {"repeat": {"count": 2, "sequence": inner}}


def step_parallel(inner):
    """Adds two levels: the parallel list, then the sequence wrapper."""

    return {"parallel": [{"sequence": inner}]}


SINGLE_LEVEL = {
    "then": step_then,
    "else": step_else,
    "choose": step_choose,
    "default": step_default,
    "repeat": step_repeat,
}


def wrap(actions, **extra):
    return {
        "alias": "Synthetic depth fixture",
        "description": "",
        "mode": "single",
        "trigger": [
            {"platform": "state", "entity_id": "input_boolean.synthetic_trigger"}
        ],
        "condition": [],
        "action": actions,
        **extra,
    }


def nest(kinds, leaf=None):
    """Nest ``leaf`` inside ``kinds`` (outermost first)."""

    inner = [deepcopy(LEAF if leaf is None else leaf)]
    for kind in reversed(kinds):
        if kind == "parallel":
            inner = [step_parallel(inner)]
        else:
            inner = [SINGLE_LEVEL[kind](inner)]
    return wrap(inner)


def levels(kinds):
    return sum(2 if kind == "parallel" else 1 for kind in kinds)


def reported_shape():
    return nest(["then", "then", "parallel", "then"])


def find_leaf(value):
    if isinstance(value, dict):
        if value.get("action") == LEAF["action"]:
            return value
        for item in value.values():
            found = find_leaf(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = find_leaf(item)
            if found is not None:
                return found
    return None


def comparable(config):
    result = compare_resource_verification("automation", config, config)
    return result.normalization_valid and result.semantic_match


class ReportedShapeTests(unittest.TestCase):
    def test_reported_shape_nests_five_levels(self):
        # The shape that was refused: the innermost action sits five
        # sequences down, one past the old limit of four.
        self.assertEqual(levels(["then", "then", "parallel", "then"]), 5)

    def test_reported_shape_is_admitted(self):
        config = reported_shape()
        normalized, categories = normalize_automation_for_verification(config)
        self.assertEqual(categories, ())
        self.assertIsNotNone(normalized)
        self.assertIsNone(automation_verification_detail_code(config))
        self.assertEqual(automation_verification_location_codes(config), ())
        self.assertTrue(comparable(config))

    def test_admission_does_not_rewrite_the_nesting(self):
        config = reported_shape()
        original = deepcopy(config)
        normalized, _ = normalize_automation_for_verification(config)
        self.assertEqual(config, original)
        # The deep leaf comes back exactly as written.
        self.assertEqual(find_leaf(normalized), LEAF)


class ExactReadbackTests(unittest.TestCase):
    def mismatches(self, approved, observed):
        result = compare_resource_verification("automation", approved, observed)
        self.assertTrue(result.normalization_valid)
        return not result.semantic_match

    def test_identical_readback_matches(self):
        approved = reported_shape()
        result = compare_resource_verification(
            "automation", approved, deepcopy(approved)
        )
        self.assertTrue(result.normalization_valid)
        self.assertTrue(result.semantic_match)

    def test_any_change_at_the_deepest_step_is_a_mismatch(self):
        approved = reported_shape()
        edits = {
            "service": lambda leaf: leaf.update(action="light.turn_off"),
            "entity": lambda leaf: leaf["target"].update(
                entity_id="light.synthetic_other"
            ),
            "value": lambda leaf: leaf["data"].update(brightness_pct=41),
            "extra data": lambda leaf: leaf["data"].update(transition=1),
            "modifier": lambda leaf: leaf.update(enabled=False),
            "alias": lambda leaf: leaf.update(alias="changed"),
        }
        for name, edit in edits.items():
            with self.subTest(name):
                observed = deepcopy(approved)
                edit(find_leaf(observed))
                self.assertTrue(self.mismatches(approved, observed))

    def test_a_changed_condition_between_the_levels_is_a_mismatch(self):
        approved = reported_shape()
        observed = deepcopy(approved)
        observed["action"][0]["then"][0]["then"][0]["parallel"][0]["sequence"][0][
            "if"
        ][0]["state"] = "off"
        self.assertTrue(self.mismatches(approved, observed))

    def test_a_dropped_or_added_deep_step_is_a_mismatch(self):
        approved = reported_shape()
        dropped = deepcopy(approved)
        inner = dropped["action"][0]["then"][0]["then"][0]["parallel"][0][
            "sequence"
        ][0]["then"]
        inner.clear()
        self.assertTrue(self.mismatches(approved, dropped))
        added = deepcopy(approved)
        inner = added["action"][0]["then"][0]["then"][0]["parallel"][0][
            "sequence"
        ][0]["then"]
        inner.append({"delay": 1})
        self.assertTrue(self.mismatches(approved, added))

    def test_readback_flattened_to_the_old_limit_is_a_mismatch(self):
        approved = reported_shape()
        observed = nest(["then", "then", "parallel"])
        self.assertTrue(self.mismatches(approved, observed))

    def test_service_alias_is_still_reported_when_deep(self):
        aliased = {**LEAF, "service": LEAF["action"]}
        del aliased["action"]
        kinds = ["then", "then", "parallel", "then"]
        approved = nest(kinds, aliased)
        _, categories = normalize_automation_for_verification(approved)
        self.assertEqual(categories, (normalize.AUTOMATION_ACTION_SERVICE_ALIAS,))
        # Home Assistant may return the same step under ``action``.
        result = compare_resource_verification(
            "automation", approved, nest(kinds)
        )
        self.assertTrue(result.normalization_valid)
        self.assertTrue(result.semantic_match)


class DepthLimitTests(unittest.TestCase):
    def test_limit_is_pinned(self):
        self.assertEqual(normalize.MAX_AUTOMATION_ACTION_DEPTH, LIMIT)

    def test_every_container_is_admitted_at_the_limit(self):
        for kind in SINGLE_LEVEL:
            with self.subTest(kind):
                config = nest([kind] * LIMIT)
                self.assertTrue(comparable(config))
                self.assertIsNone(automation_verification_detail_code(config))

    def test_every_container_is_refused_one_past_the_limit(self):
        for kind in SINGLE_LEVEL:
            with self.subTest(kind):
                config = nest([kind] * (LIMIT + 1))
                self.assertFalse(comparable(config))
                self.assertEqual(
                    automation_verification_detail_code(config), SEQUENCE_RULE
                )
                paths = [
                    code
                    for code in automation_verification_location_codes(config)
                    if code.startswith(normalize.AUTOMATION_VERIFIER_PATH_PREFIX)
                ]
                self.assertTrue(paths)

    def test_parallel_counts_two_levels(self):
        at_limit = nest(["parallel"] * (LIMIT // 2))
        self.assertEqual(levels(["parallel"] * (LIMIT // 2)), LIMIT)
        self.assertTrue(comparable(at_limit))
        past = nest(["parallel"] * (LIMIT // 2 + 1))
        self.assertFalse(comparable(past))
        self.assertEqual(automation_verification_detail_code(past), SEQUENCE_RULE)

    def test_mixed_nesting_is_counted_by_levels(self):
        kinds = ["then", "choose", "parallel", "repeat", "else", "default", "then"]
        self.assertEqual(levels(kinds), LIMIT)
        self.assertTrue(comparable(nest(kinds)))
        past = nest([*kinds, "then"])
        self.assertFalse(comparable(past))
        self.assertEqual(automation_verification_detail_code(past), SEQUENCE_RULE)

    def test_parallel_wrapper_one_past_the_limit_is_refused(self):
        singles = ["then", "choose", "repeat", "else", "default", "then"]
        # Six levels, then a parallel list (7) and its wrapper sequence (8).
        self.assertTrue(comparable(nest([*singles, "parallel"])))
        # Seven levels: the wrapper list sits at the limit, its sequence one
        # past it.
        past = nest([*singles, "then", "parallel"])
        self.assertFalse(comparable(past))
        self.assertEqual(automation_verification_detail_code(past), SEQUENCE_RULE)
        # Eight levels: the parallel list itself is one past the limit.
        past = nest([*singles, "then", "then", "parallel"])
        self.assertFalse(comparable(past))
        self.assertEqual(automation_verification_detail_code(past), SEQUENCE_RULE)

    def test_a_very_deep_tree_is_refused_by_rule_not_by_recursion(self):
        # Well past the limit and well under the interpreter's recursion
        # limit: the verifier refuses by its own rule, with a bounded code.
        config = nest(["then"] * 60)
        self.assertFalse(comparable(config))
        self.assertEqual(automation_verification_detail_code(config), SEQUENCE_RULE)
        for code in automation_verification_location_codes(config):
            self.assertLessEqual(len(code), 96)

    def test_non_list_sequences_are_still_refused_at_the_top(self):
        config = {"action": {"delay": 1}}
        self.assertEqual(automation_verification_detail_code(config), SEQUENCE_RULE)


class DeepRefusalsStayTests(unittest.TestCase):
    """The depth change must not widen what the verifier accepts."""

    KINDS = ["then", "choose", "repeat", "else", "default", "then", "choose"]

    def refused(self, leaf, rule):
        config = nest(self.KINDS, leaf)
        self.assertFalse(comparable(config))
        self.assertEqual(
            automation_verification_detail_code(config),
            "automation_verifier_" + rule,
        )
        self.assertTrue(
            [
                code
                for code in automation_verification_location_codes(config)
                if code.startswith(normalize.AUTOMATION_VERIFIER_PATH_PREFIX)
            ]
        )
        # The same leaf at the top level is refused by the same rule.
        flat = wrap([deepcopy(leaf)])
        self.assertEqual(
            automation_verification_detail_code(flat),
            "automation_verifier_" + rule,
        )

    def test_unknown_action_family_stays_refused(self):
        self.refused({"and": []}, "unsupported_automation_action_family")

    def test_unknown_field_on_a_service_action_stays_refused(self):
        self.refused(
            {"action": "light.turn_on", "entity_id": "light.x"},
            "unsupported_automation_service_action_fields",
        )

    def test_orphan_conditional_stays_refused(self):
        self.refused(
            {"repeat": {"count": 1, "sequence": []}, "else": []},
            "orphan_automation_conditional_action",
        )

    def test_orphan_default_stays_refused(self):
        self.refused(
            {"repeat": {"count": 1, "sequence": []}, "default": []},
            "orphan_automation_default_action",
        )

    def test_ambiguous_family_stays_refused(self):
        self.refused(
            {"delay": 1, "wait_template": "x"},
            "ambiguous_automation_action_family",
        )

    def test_sequence_wrapper_outside_parallel_stays_refused(self):
        self.refused({"sequence": []}, "unsupported_automation_sequence_action")

    def test_unknown_conditional_field_stays_refused(self):
        self.refused(
            {"if": condition(), "then": [], "unknown_key": 1},
            "unsupported_automation_conditional_action",
        )

    def test_non_dict_step_stays_refused(self):
        self.refused("x", "unsupported_automation_action_step")

    def test_unknown_key_inside_a_deep_container_stays_refused(self):
        config = nest(["then", "then", "parallel", "then"])
        deep = config["action"][0]["then"][0]["then"][0]["parallel"][0]
        deep["sequence"][0]["unknown_key"] = 1
        self.assertFalse(comparable(config))
        self.assertEqual(
            automation_verification_detail_code(config),
            "automation_verifier_unsupported_automation_conditional_action",
        )

    def test_unknown_key_in_a_deep_choose_branch_stays_refused(self):
        config = nest(["choose"] * 6)
        branch = config["action"][0]["choose"][0]
        for _ in range(5):
            branch = branch["sequence"][0]["choose"][0]
        branch["unknown_key"] = 1
        self.assertFalse(comparable(config))
        self.assertEqual(
            automation_verification_detail_code(config),
            "automation_verifier_unsupported_automation_choose_branch",
        )


if __name__ == "__main__":
    unittest.main()
