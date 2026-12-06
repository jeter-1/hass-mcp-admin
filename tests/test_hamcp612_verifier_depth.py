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
of the action descent is checked before the verifier descends, so that descent
is bounded by ``MAX_AUTOMATION_ACTION_DEPTH``.  The key walks that run first
(``_verification_keys_are_strings``) are not bounded by it; a configuration
nested a few hundred levels still raises ``RecursionError`` there (HAMCP-623).
Unknown keys, unknown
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
from ha_mcp_engineering.governance import risk
from ha_mcp_engineering.governance.risk import automation_action_consequence_profile

SEQUENCE_RULE = "automation_verifier_unsupported_automation_action_sequence"
PARALLEL_RULE = "automation_verifier_unsupported_automation_parallel_action"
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
        for value in ("light.turn_on", 1, True, None):
            with self.subTest(repr(value)):
                config = {"action": value}
                self.assertEqual(
                    automation_verification_detail_code(config), SEQUENCE_RULE
                )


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


# D19 (option B): Core reads one step where a sequence is expected as a list
# of one.  The verifier and the risk walker do the same; any other non-list
# value is still refused or still unresolved.
UNLOCK = {"action": "lock.unlock", "target": {"entity_id": "lock.synthetic_door"}}
FORMS = (
    "then",
    "else",
    "parallel",
    "choose.sequence",
    "default",
    "repeat.sequence",
    "root",
)
NESTING_FORMS = tuple(kind for kind in FORMS if kind != "root")


def step_of(kind, container):
    """One step of ``kind`` holding ``container`` (a dict or a list)."""

    return {
        "then": lambda: {"if": condition(), "then": container},
        "else": lambda: {"if": condition(), "then": [], "else": container},
        "parallel": lambda: {"parallel": container},
        "choose.sequence": lambda: {
            "choose": [{"conditions": condition(), "sequence": container}]
        },
        "default": lambda: {"choose": [], "default": container},
        "repeat.sequence": lambda: {
            "repeat": {"count": 1, "sequence": container}
        },
    }[kind]()


def form(kind, leaf, single=True):
    """The action root with ``leaf`` as one step, or as a list of one."""

    held = deepcopy(leaf) if single else [deepcopy(leaf)]
    if kind == "root":
        return held
    return [step_of(kind, held)]


def single_chain(kind, count):
    """``count`` single-step containers of ``kind`` around the leaf."""

    inner = deepcopy(LEAF)
    for _ in range(count):
        inner = step_of(kind, inner)
    return wrap([inner])


def profile(action):
    return automation_action_consequence_profile(
        {
            "alias": "s",
            "trigger": [{"platform": "event", "event_type": "x"}],
            "action": action,
        }
    )


class SingleStepVerifierTests(unittest.TestCase):
    def test_every_single_step_form_is_admitted(self):
        for kind in FORMS:
            with self.subTest(kind):
                config = wrap(form(kind, LEAF))
                self.assertIsNone(automation_verification_detail_code(config))
                self.assertTrue(comparable(config))

    def test_a_single_step_reads_as_the_list_of_one(self):
        for kind in FORMS:
            with self.subTest(kind):
                self.assertEqual(
                    normalize_automation_for_verification(
                        wrap(form(kind, LEAF))
                    ),
                    normalize_automation_for_verification(
                        wrap(form(kind, LEAF, single=False))
                    ),
                )

    def test_readback_in_either_form_matches(self):
        for kind in FORMS:
            with self.subTest(kind):
                for sent, read in ((True, False), (False, True)):
                    result = compare_resource_verification(
                        "automation",
                        wrap(form(kind, LEAF, single=sent)),
                        wrap(form(kind, LEAF, single=read)),
                    )
                    self.assertTrue(result.normalization_valid)
                    self.assertTrue(result.semantic_match)

    def test_a_changed_step_in_single_form_is_a_mismatch(self):
        for kind in FORMS:
            with self.subTest(kind):
                changed = deepcopy(LEAF)
                changed["data"]["brightness_pct"] = 41
                result = compare_resource_verification(
                    "automation",
                    wrap(form(kind, LEAF)),
                    wrap(form(kind, changed)),
                )
                self.assertTrue(result.normalization_valid)
                self.assertFalse(result.semantic_match)
                # Also against the list form of the changed step.
                result = compare_resource_verification(
                    "automation",
                    wrap(form(kind, LEAF)),
                    wrap(form(kind, changed, single=False)),
                )
                self.assertFalse(result.semantic_match)

    def test_single_steps_count_levels_like_lists(self):
        for kind in NESTING_FORMS:
            with self.subTest(kind):
                self.assertTrue(comparable(single_chain(kind, LIMIT)))
                past = single_chain(kind, LIMIT + 1)
                self.assertFalse(comparable(past))
                self.assertEqual(
                    automation_verification_detail_code(past), SEQUENCE_RULE
                )

    def test_a_non_dict_non_list_container_is_still_refused(self):
        for kind in NESTING_FORMS:
            for value in ("light.turn_on", 7, True, None):
                with self.subTest(kind=kind, value=repr(value)):
                    config = wrap([step_of(kind, value)])
                    self.assertFalse(comparable(config))
                    # A parallel step checks its own container first.
                    self.assertEqual(
                        automation_verification_detail_code(config),
                        PARALLEL_RULE if kind == "parallel" else SEQUENCE_RULE,
                    )

    def test_a_non_dict_step_inside_a_single_form_is_still_refused(self):
        for kind in NESTING_FORMS:
            with self.subTest(kind):
                config = wrap([step_of(kind, ["light.turn_on"])])
                self.assertFalse(comparable(config))
                self.assertEqual(
                    automation_verification_detail_code(config),
                    "automation_verifier_unsupported_automation_action_step",
                )

    def test_an_unknown_key_in_a_single_step_is_still_refused(self):
        for kind in FORMS:
            with self.subTest(kind):
                leaf = deepcopy(LEAF)
                leaf["unknown_key"] = 1
                config = wrap(form(kind, leaf))
                self.assertFalse(comparable(config))
                self.assertIsNotNone(automation_verification_detail_code(config))

    def test_an_unknown_family_as_a_single_step_is_still_refused(self):
        for kind in FORMS:
            with self.subTest(kind):
                config = wrap(form(kind, {"unknown_family": 1}))
                self.assertFalse(comparable(config))
                self.assertIsNotNone(automation_verification_detail_code(config))


class SingleStepRiskTests(unittest.TestCase):
    """A single step is classified like the list of one (risk.py)."""

    def test_a_safety_critical_leaf_is_tagged_in_every_single_form(self):
        for kind in FORMS:
            with self.subTest(kind):
                single = profile(form(kind, UNLOCK))
                self.assertEqual(single["physical_consequence"], "safety_critical")
                self.assertTrue(single["complete"])
                self.assertTrue(single["semantic_complete"])

    def test_the_single_profile_equals_the_list_of_one_profile(self):
        # The three fingerprints hash the structure as written, so they stay
        # sensitive to the form; every classification field is equal.
        written = {
            "effect_projection_fingerprint",
            "effect_structure_fingerprint",
            "evidence_fingerprint",
        }
        for leaf in (UNLOCK, LEAF):
            for kind in FORMS:
                with self.subTest(kind=kind, leaf=leaf["action"]):
                    single = profile(form(kind, leaf))
                    listed = profile(form(kind, leaf, single=False))
                    self.assertEqual(
                        {k: v for k, v in single.items() if k not in written},
                        {k: v for k, v in listed.items() if k not in written},
                    )
                    self.assertEqual(
                        {k for k in single if single[k] != listed[k]}, written
                    )

    def test_a_non_dict_non_list_container_stays_unresolved(self):
        for kind in NESTING_FORMS:
            for value in ("lock.unlock", 7, True, None):
                with self.subTest(kind=kind, value=repr(value)):
                    result = profile([step_of(kind, value)])
                    self.assertFalse(result["complete"])
                    self.assertFalse(result["semantic_complete"])
                    self.assertNotEqual(
                        result["physical_consequence"], "safety_critical"
                    )

    def test_unresolved_paths_name_the_container_not_a_step(self):
        # The walker's evidence points at the value that could not be read.
        # A single step has none; anything else is named at its container.
        for kind in NESTING_FORMS:
            with self.subTest(kind=kind, value="dict"):
                self.assertEqual(
                    list(risk._unresolved_action_paths(form(kind, UNLOCK), "action")),
                    [],
                )
            for value in ("lock.unlock", 7, True, None):
                with self.subTest(kind=kind, value=repr(value)):
                    step = step_of(kind, value)
                    found = list(risk._unresolved_action_paths([step], "action"))
                    self.assertEqual(len(found), 1)
                    self.assertFalse(found[0].endswith("]"), found)

    def test_a_non_dict_step_in_a_single_form_stays_unresolved(self):
        for kind in NESTING_FORMS:
            with self.subTest(kind):
                result = profile([step_of(kind, ["lock.unlock"])])
                self.assertFalse(result["semantic_complete"])

if __name__ == "__main__":
    unittest.main()
