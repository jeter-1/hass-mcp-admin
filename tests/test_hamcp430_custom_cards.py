"""HAMCP-430(a): common custom dashboard cards are read, and what is not read is said.

The walker reads a ``custom:`` card's generic keys (``entity``, ``entities``,
``entity_id``) and its explicit tap, hold and double-tap actions, plus two
pinned card shapes: Mushroom v5.4.0 chips and ApexCharts v3.2.0 series (source
lines in docs/evidence/dashboard-analysis-source-review.json,
``hamcp430_custom_card_sources``). It infers no default action. Every custom
card keeps one ``custom_card_unparsed`` gap naming its bounded card type, so a
card with no reference found never reads as proof of none. All values are
synthetic.
"""

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dashboard_analysis import contracts as c  # noqa: E402
from ha_mcp_engineering.dashboard_analysis import models  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.dependency_reader import (  # noqa: E402
    _EMPTY_REGISTRY, _EMPTY_STATES, summarize_scan,
)
from ha_mcp_engineering.dashboard_analysis.models import validate_projection  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.provider import project_inventory  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.rules import scan  # noqa: E402

SECRET = "synthetic-not-a-credential"


def run_scan(cards, *, known_secrets=()):
    config = {"views": [{"cards": cards}]}
    result = scan(config, "sha256:" + "a" * 64, project_inventory("states", []),
                  project_inventory("registry", []), core_version="2026.11.3",
                  known_secrets=known_secrets)
    validate_projection({"model": c.MODEL, "requested_path": "home", "canonical_path": "home"},
                        result["items"], known_secrets=known_secrets)
    for item in result["items"]:
        node = config
        for key in item["pointer"].split("/")[1:]:
            node = node[int(key)] if type(node) is list else node[key]
    return result


def references(result):
    return [(x["entity_id"], x["rule_id"], x["pointer"]) for x in result["items"]
            if x["kind"] == "entity_reference"]


def controls(result):
    return [x for x in result["items"] if x["kind"] == "control"]


def unparsed(result):
    return [(x["pointer"], x["card_type"]) for x in result["items"]
            if x["kind"] == "coverage_gap" and x["reason"] == "custom_card_unparsed"]


class GenericKeyTests(unittest.TestCase):
    def test_entity_entities_and_entity_id_are_read_from_any_custom_card(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one",
                            "entities": ["sensor.two", {"entity": "sensor.three"}, {"type": "divider"}],
                            "entity_id": ["switch.four", "switch.five"]}])
        self.assertEqual(references(result), [
            ("light.one", "custom_card_entity", "/views/0/cards/0/entity"),
            ("switch.four", "custom_card_entity", "/views/0/cards/0/entity_id/0"),
            ("switch.five", "custom_card_entity", "/views/0/cards/0/entity_id/1"),
            ("sensor.two", "custom_card_entity", "/views/0/cards/0/entities/0"),
            ("sensor.three", "custom_card_entity", "/views/0/cards/0/entities/1/entity"),
        ])
        # The divider member is not a reference shape: a gap, not a guess.
        self.assertIn(("coverage_gap", "/views/0/cards/0/entities/2", "unsupported_component"),
                      [(x["kind"], x["pointer"], x.get("reason")) for x in result["items"]])

    def test_a_single_string_entity_id_is_read(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity_id": "light.single"}])
        self.assertEqual(references(result),
                         [("light.single", "custom_card_entity", "/views/0/cards/0/entity_id")])

    def test_every_custom_card_keeps_one_unparsed_gap_and_partial_coverage(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one"}])
        self.assertEqual(unparsed(result), [("/views/0/cards/0", "custom:synthetic-card")])
        self.assertEqual(result["coverage"]["references"], "partial")
        self.assertEqual(result["coverage"]["controls"], "partial")
        # No reference found is still not proof of none.
        empty = run_scan([{"type": "custom:synthetic-card", "content": "{{ states('light.hidden') }}"}])
        self.assertEqual(references(empty), [])
        self.assertEqual(unparsed(empty), [("/views/0/cards/0", "custom:synthetic-card")])
        self.assertEqual(empty["coverage"]["references"], "partial")
        self.assertNotIn("light.hidden", json.dumps(empty))

    def test_explicit_perform_action_targets_are_read_and_no_default_is_inferred(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one",
            "tap_action": {"action": "perform-action", "perform_action": "light.turn_on",
                           "target": {"entity_id": "light.target"}},
            "hold_action": {"action": "call-service", "service": "switch.toggle",
                            "data": {"entity_id": ["switch.a", "switch.b"]}}}])
        found = controls(result)
        self.assertEqual([(x["slot"], x["rule_id"], x["service"], x["target_references"], x["target_expansion"],
                           x["provenance"]) for x in found], [
            ("tap_action", "custom_card_action", "light.turn_on", ["light.target"], "literal",
             "explicit_configuration"),
            ("hold_action", "custom_card_action", "switch.toggle", ["switch.a", "switch.b"], "literal",
             "explicit_configuration"),
        ])
        self.assertIn(("light.target", "literal_target", "/views/0/cards/0/tap_action/target/entity_id"),
                      references(result))
        self.assertIn(("switch.b", "literal_target", "/views/0/cards/0/hold_action/data/entity_id/1"),
                      references(result))
        # No double_tap control was configured and none is inferred.
        self.assertNotIn("double_tap_action", [x["slot"] for x in found])

    def test_toggle_on_an_unknown_custom_card_has_no_assumed_target(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one",
                            "tap_action": {"action": "toggle"}}])
        (control,) = controls(result)
        self.assertEqual((control["target_references"], control["target_expansion"]), ([], "unknown"))

    def test_custom_card_visibility_is_walked_and_marks_conditional(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one", "visibility": [
            {"condition": "state", "entity": "sensor.hidden", "state": "on"}]}])
        # The frontend applies visibility to every card, custom ones included.
        self.assertEqual([(x["entity_id"], x["rule_id"], x["conditional"]) for x in result["items"]
                          if x["kind"] == "entity_reference"],
                         [("sensor.hidden", "condition_entity", True), ("light.one", "custom_card_entity", True)])

    def test_visible_and_disabled_custom_cards_are_conditional(self):
        for extra in ({"visible": False}, {"disabled": True}):
            with self.subTest(extra=extra):
                result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one",
                                    "tap_action": {"action": "toggle"}, **extra}])
                self.assertEqual({(x["kind"], x["conditional"]) for x in result["items"]},
                                 {("coverage_gap", True), ("entity_reference", True), ("control", True)})
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one", "disabled": False}])
        self.assertEqual({x["conditional"] for x in result["items"]}, {False})

    def test_custom_views_and_sections_are_not_custom_cards(self):
        config = {"views": [{"type": "custom:synthetic-view", "entity": "light.view"},
                            {"type": "sections", "sections": [
                                {"type": "custom:synthetic-section", "entity": "light.section"}]}]}
        result = scan(config, "sha256:" + "a" * 64, project_inventory("states", []),
                      project_inventory("registry", []), core_version="2026.11.3")
        self.assertEqual([(x["kind"], x["pointer"], x.get("reason")) for x in result["items"]], [
            ("coverage_gap", "/views/0", "unsupported_component"),
            ("coverage_gap", "/views/1/sections/0", "unsupported_component"),
        ])
        self.assertNotIn("card_type", json.dumps(result))

    def test_nested_cards_inside_a_custom_card_are_not_walked(self):
        result = run_scan([{"type": "custom:synthetic-stack", "cards": [
            {"type": "button", "entity": "light.inner"}]}])
        self.assertNotIn("light.inner", json.dumps(result))
        self.assertEqual(unparsed(result), [("/views/0/cards/0", "custom:synthetic-stack")])

    def test_dynamic_values_stay_gaps_and_never_reach_output(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "{{ secret }}",
                            "entities": [SECRET], "entity_id": [{"x": 1}]}], known_secrets=(SECRET,))
        self.assertEqual(references(result), [])
        encoded = json.dumps(result)
        self.assertNotIn("secret", encoded.replace("custom:synthetic-card", ""))
        self.assertNotIn(SECRET, encoded)

    def test_standard_cards_are_unchanged_beside_custom_cards(self):
        result = run_scan([{"type": "custom:synthetic-card", "entity": "light.one"},
                           {"type": "tile", "entity": "light.two"}])
        self.assertIn(("light.two", "literal_entity", "/views/0/cards/1/entity"), references(result))


class CardTypeBoundTests(unittest.TestCase):
    def card_type(self, value, known_secrets=()):
        (gap,) = unparsed(run_scan([{"type": value}], known_secrets=known_secrets))
        return gap[1]

    def test_a_bounded_slug_is_named(self):
        self.assertEqual(self.card_type("custom:mushroom-template-card"), "custom:mushroom-template-card")
        self.assertEqual(self.card_type("custom:" + "a" * 64), "custom:" + "a" * 64)

    def test_only_a_custom_prefixed_string_is_named(self):
        from ha_mcp_engineering.dashboard_analysis.rules import custom_card_type

        for value in ("foobar:mushroom", "mushroom-template-card", "xcustom:a", None, 1, ["custom:a"]):
            with self.subTest(value=value):
                self.assertEqual(custom_card_type(value), "other")
        self.assertEqual(custom_card_type("custom:a"), "custom:a")

    def test_long_hostile_and_secret_shaped_slugs_are_other(self):
        for value in ("custom:" + "a" * 65, "custom:", "custom:Upper-Case", "custom:two words",
                      'custom:quote"card', "custom:path/card", "custom:dot.card", "custom:été"):
            with self.subTest(value=value):
                self.assertEqual(self.card_type(value), "other")
        self.assertEqual(self.card_type("custom:" + SECRET, known_secrets=(SECRET,)), "other")

    def test_card_type_is_a_closed_projection_field(self):
        item = {"kind": "coverage_gap", "pointer": "", "reason": "custom_card_unparsed"}
        for value in ("custom:" + "a" * 64, "other"):
            validate_projection({"model": c.MODEL, "requested_path": "h", "canonical_path": "h"},
                                [{**item, "card_type": value}])
        for value in ("custom:" + "a" * 65, "custom:A", "button", "", None, 1):
            with self.subTest(value=value), self.assertRaises(c.AnalysisError):
                validate_projection({"model": c.MODEL, "requested_path": "h", "canonical_path": "h"},
                                    [{**item, "card_type": value}])

    def test_new_closed_values_are_admitted_and_nothing_else(self):
        self.assertLessEqual({"custom_card_entity", "custom_card_action"}, models._ENUMS["rule_id"])
        self.assertIn("custom_card_unparsed", models._ENUMS["reason"])
        for pointer in ("/views/0/cards/0/chips/1/entity", "/views/0/cards/0/series/2/entity"):
            self.assertTrue(models._POINTER.fullmatch(pointer))


class MushroomTests(unittest.TestCase):
    """Mushroom v5.4.0: cards hand their own config, entity included, to the action handler."""

    def test_template_card_entity_entity_id_and_icon_actions(self):
        result = run_scan([{"type": "custom:mushroom-template-card", "entity": "light.lamp",
                            "entity_id": ["sensor.extra"],
                            "tap_action": {"action": "toggle"},
                            "icon_hold_action": {"action": "more-info"}}])
        self.assertEqual(references(result)[:2], [
            ("light.lamp", "custom_card_entity", "/views/0/cards/0/entity"),
            ("sensor.extra", "custom_card_entity", "/views/0/cards/0/entity_id/0"),
        ])
        self.assertEqual([(x["slot"], x["interaction"], x["target_references"], x["target_expansion"])
                          for x in controls(result)], [
            ("tap_action", "toggle", ["light.lamp"], "literal"),
            ("icon_hold_action", "more-info", ["light.lamp"], "literal"),
        ])
        self.assertEqual(unparsed(result), [("/views/0/cards/0", "custom:mushroom-template-card")])

    def test_icon_actions_are_read_only_on_the_template_card(self):
        # In v5.4.0 only the template card handles icon_* actions.
        result = run_scan([{"type": "custom:mushroom-light-card", "entity": "light.lamp",
                            "icon_tap_action": {"action": "toggle"}}])
        self.assertEqual(references(result), [("light.lamp", "custom_card_entity", "/views/0/cards/0/entity")])
        self.assertEqual(controls(result), [])

    def test_mushroom_semantics_follow_only_the_bounded_type(self):
        # A type reported as "other" gets no Mushroom semantics: a toggle has no
        # assumed target and icon actions are not read.
        for card_type, known in (("custom:mushroom-UPPER", ()), ("custom:mushroom-" + SECRET, (SECRET,))):
            with self.subTest(card_type=card_type):
                result = run_scan([{"type": card_type, "entity": "light.lamp",
                                    "tap_action": {"action": "toggle"},
                                    "icon_tap_action": {"action": "toggle"}}], known_secrets=known)
                self.assertEqual(unparsed(result), [("/views/0/cards/0", "other")])
                self.assertEqual([(x["slot"], x["target_references"], x["target_expansion"])
                                  for x in controls(result)], [("tap_action", [], "unknown")])

    def test_a_pinned_name_that_holds_a_secret_gets_no_pinned_shape(self):
        # A pinned card name that holds a known secret is reported as "other",
        # so none of its pinned shapes is read: no icon actions, chips or series.
        cases = (
            ("custom:mushroom-template-card", "template-card",
             {"entity": "light.lamp", "icon_tap_action": {"action": "toggle"}}),
            ("custom:mushroom-chips-card", "chips-card",
             {"chips": [{"type": "entity", "entity": "sensor.chip"}]}),
            ("custom:apexcharts-card", "apexcharts", {"series": [{"entity": "sensor.series"}]}),
        )
        for card_type, known, body in cases:
            with self.subTest(card_type=card_type):
                result = run_scan([{"type": card_type, **body}], known_secrets=(known,))
                self.assertEqual(unparsed(result), [("/views/0/cards/0", "other")])
                self.assertEqual(controls(result), [])
                self.assertEqual(references(result), [
                    ("light.lamp", "custom_card_entity", "/views/0/cards/0/entity")] if "entity" in body else [])

    def test_the_chips_card_itself_is_not_an_action_parent(self):
        # The chips card holds only chips; its own entity is not an action target.
        result = run_scan([{"type": "custom:mushroom-chips-card", "entity": "light.lamp",
                            "tap_action": {"action": "toggle"}}])
        self.assertEqual([(x["slot"], x["target_references"], x["target_expansion"])
                          for x in controls(result)], [("tap_action", [], "unknown")])

    def test_a_conditional_chip_is_conditional_on_an_unconditional_card(self):
        result = run_scan([{"type": "custom:mushroom-chips-card", "chips": [
            {"type": "conditional", "conditions": [], "chip": {"type": "entity", "entity": "light.x"}},
            {"type": "entity", "entity": "sensor.shown"}]}])
        self.assertEqual([(x["kind"], x["pointer"], x["conditional"]) for x in result["items"]
                          if x["pointer"].startswith("/views/0/cards/0/chips")], [
            ("coverage_gap", "/views/0/cards/0/chips/0", True),
            ("entity_reference", "/views/0/cards/0/chips/1/entity", False),
        ])

    def test_chips_entities_and_actions(self):
        result = run_scan([{"type": "custom:mushroom-chips-card", "chips": [
            {"type": "entity", "entity": "sensor.chip", "tap_action": {"action": "more-info"}},
            {"type": "template", "entity_id": ["binary_sensor.door"],
             "hold_action": {"action": "perform-action", "perform_action": "lock.lock",
                             "target": {"entity_id": "lock.front"}}},
            {"type": "conditional", "conditions": [{"entity": "sensor.gate", "state": "on"}],
             "chip": {"type": "entity", "entity": "light.inside_conditional"}},
            "not-a-chip"]}])
        refs = references(result)
        self.assertIn(("sensor.chip", "custom_card_entity", "/views/0/cards/0/chips/0/entity"), refs)
        self.assertIn(("binary_sensor.door", "custom_card_entity", "/views/0/cards/0/chips/1/entity_id/0"), refs)
        self.assertIn(("lock.front", "literal_target", "/views/0/cards/0/chips/1/hold_action/target/entity_id"),
                      refs)
        self.assertEqual([(x["pointer"], x["interaction"], x["target_references"]) for x in controls(result)], [
            ("/views/0/cards/0/chips/0/tap_action", "more-info", ["sensor.chip"]),
            ("/views/0/cards/0/chips/1/hold_action", "perform-action", ["lock.front"]),
        ])
        gaps = {(x["pointer"], x["reason"]) for x in result["items"] if x["kind"] == "coverage_gap"}
        # The conditional chip is not walked: a gap at the chip, and nothing invented.
        self.assertIn(("/views/0/cards/0/chips/2", "unsupported_component"), gaps)
        self.assertIn(("/views/0/cards/0/chips/3", "malformed_selector"), gaps)
        self.assertNotIn("light.inside_conditional", json.dumps(result))
        self.assertNotIn("sensor.gate", json.dumps(result))

    def test_chips_are_read_only_on_the_chips_card(self):
        # Another Mushroom card is not a chips card either.
        for card_type in ("custom:synthetic-card", "custom:mushroom-light-card"):
            with self.subTest(card_type=card_type):
                result = run_scan([{"type": card_type, "chips": [{"type": "entity", "entity": "light.x"}]}])
                self.assertEqual(references(result), [])


class ApexChartsTests(unittest.TestCase):
    """ApexCharts v3.2.0: ``series[].entity`` is the required entity of each series."""

    def test_series_entities(self):
        result = run_scan([{"type": "custom:apexcharts-card", "series": [
            {"entity": "sensor.power"}, {"entity": "sensor.energy", "name": "synthetic"},
            {"name": "edges only"}, "sensor.not_a_series"]}])
        self.assertEqual(references(result), [
            ("sensor.power", "custom_card_entity", "/views/0/cards/0/series/0/entity"),
            ("sensor.energy", "custom_card_entity", "/views/0/cards/0/series/1/entity"),
        ])
        gaps = {(x["pointer"], x["reason"]) for x in result["items"] if x["kind"] == "coverage_gap"}
        # A series with no entity (a rangeArea naming only its edges) is valid
        # but unread; a series that is not an object is malformed.
        self.assertIn(("/views/0/cards/0/series/2", "unsupported_component"), gaps)
        self.assertIn(("/views/0/cards/0/series/3", "malformed_selector"), gaps)
        self.assertEqual(unparsed(result), [("/views/0/cards/0", "custom:apexcharts-card")])

    def test_series_are_read_only_on_the_apexcharts_card(self):
        result = run_scan([{"type": "custom:synthetic-card", "series": [{"entity": "sensor.power"}]}])
        self.assertEqual(references(result), [])


class DependencySummaryTests(unittest.TestCase):
    """The dependency index keeps the references and counts unparsed custom cards per type."""

    def summary(self, cards):
        config = {"views": [{"cards": cards}]}
        result = scan(config, "h" * 64, _EMPTY_STATES, _EMPTY_REGISTRY, core_version="2026.11.3")
        return summarize_scan(config, result)

    def test_custom_types_are_counted_and_references_kept(self):
        summary = self.summary([
            {"type": "custom:mushroom-template-card", "entity": "light.a"},
            {"type": "custom:mushroom-template-card", "entity": "light.b"},
            {"type": "custom:apexcharts-card", "series": [{"entity": "sensor.c"}]},
            {"type": "custom:" + "x" * 65}])
        self.assertEqual(summary["custom_types"], {"custom:mushroom-template-card": 2,
                                                   "custom:apexcharts-card": 1, "other": 1})
        self.assertEqual(summary["gaps"], {"custom_card_unparsed": 4})
        self.assertEqual([x["entity_id"] for x in summary["items"]], ["light.a", "light.b", "sensor.c"])
        self.assertEqual({x["rule_id"] for x in summary["items"]}, {"custom_card_entity"})

    def test_no_custom_cards_means_no_custom_types(self):
        self.assertEqual(self.summary([{"type": "tile", "entity": "light.a"}])["custom_types"], {})


class CustomCardWarningTests(unittest.TestCase):
    """The dependency warning names bounded types, screens them and stays short."""

    def test_types_are_ranked_screened_and_bounded(self):
        from collections import Counter

        from ha_mcp_engineering.dependency import global_sources as g

        types = Counter({f"custom:synthetic-{i:02d}": 1 for i in range(12)})
        types.update({"custom:apexcharts-card": 3, "custom:" + SECRET: 2})
        line = g._custom_card_warning(types, SECRET)
        self.assertNotIn(SECRET, line)
        self.assertTrue(line.startswith(
            "Custom cards: references were read only from their entity keys, explicit actions and "
            "reviewed shapes; unparsed parts by card type: custom:apexcharts-card 3, other 2, "
            "custom:synthetic-00 1, "))
        # Ten types shown (apexcharts, other and eight synthetic), four more counted.
        self.assertEqual(line.count(", custom:synthetic-"), g.MAX_CUSTOM_CARD_TYPES - 2)
        self.assertTrue(line.endswith(", and 4 other types"))
        self.assertTrue(g._custom_card_warning(Counter({"custom:a": 1}), SECRET).endswith(
            "unparsed parts by card type: custom:a 1"))

    def test_an_unbounded_type_is_reported_as_other(self):
        from collections import Counter

        from ha_mcp_engineering.dependency import global_sources as g

        for value in ("unbounded text", "custom:Upper", "custom:" + "a" * 65, "mushroom", 7):
            with self.subTest(value=value):
                self.assertTrue(g._custom_card_warning(Counter({value: 1}), SECRET).endswith(
                    "unparsed parts by card type: other 1"))


class CustomCardWarningOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_custom_card_line_survives_the_ten_warning_cap(self):
        from ha_mcp_engineering.dependency import global_sources as g
        from tests.test_hamcp227_global_sources import FakeReader

        documents = {"lovelace": {"views": [{"cards": [{"type": "custom:synthetic-card", "entity": "light.a"}]}]}}
        failures = {}
        for index, reason in enumerate(sorted(c.REASONS)[:12]):
            documents[f"synthetic-{index}"] = {}
            failures[f"synthetic-{index}"] = reason
        result = await g.collect_dashboard_sources(FakeReader(documents, failures=failures), secret=SECRET)
        warnings = result["coverage"].warnings
        self.assertGreater(len(warnings), 10)
        self.assertEqual(warnings[0], "Dashboards read: 1 of 13 listed; 12 not read")
        line = ("Custom cards: references were read only from their entity keys, explicit actions and "
                "reviewed shapes; unparsed parts by card type: custom:synthetic-card 1")
        self.assertEqual(warnings[1], line)
        self.assertIn(line, result["coverage"].public()["warnings"])


if __name__ == "__main__":
    unittest.main()
