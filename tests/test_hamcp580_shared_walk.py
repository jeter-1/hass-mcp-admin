"""HAMCP-580 x HAMCP-619 (release 2.18.0): template script fields on the shared walk.

#749 (HAMCP-580) walks each template entity's per-platform script fields for
service names; #743 (HAMCP-619) moved the action walk into the shared
``_walk_action_steps`` that the service-name and target extractors both use.
The architect's ruling for the merge:

1. the script-field walks go through the shared walk with ONE node budget per
   document, the same budget as the root walk, so a document's total work
   stays bounded;
2. the target extractor walks the same script fields, so a target in a
   template button's ``press`` or a switch's ``turn_on`` counts as a consumer.
   A ``use_blueprint`` section, whose scripts the blueprint supplies, is a
   named target gap as it is a named service gap.

Every value is synthetic. No network, no live Home Assistant.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.dependency.extraction import (  # noqa: E402
    MAX_SERVICE_ACTION_NODES,
    extract_service_references,
    extract_target_steps,
)
from tests.test_hamcp580_ui_template_helpers import (  # noqa: E402
    OTHER_HELPER,
    HelperCase,
    helper_row,
    stored_entry,
    switch_options,
)

AREA = "synthetic_area_580"
DEVICE = "synthetic_device_580"
BUTTON_SERVICE = "synthetic_domain_580.press"
BLUEPRINT_TARGET_GAP = "target_reference_template_blueprint_not_walked"
NODES = {"service": "service_reference_nodes_exceeded", "target": "target_reference_nodes_exceeded"}


def steps(count: int) -> list[dict]:
    """``count`` steps that call nothing, so only the node budget can stop the walk."""

    return [{"delay": 1} for _ in range(count)]


def run(kind: str, config: dict, platform: str | None) -> dict[str, int]:
    common = dict(source_type="template", source_id="template[0].switch[0]",
                  source_entity_id=None, template_platform=platform)
    if kind == "service":
        _, gaps = extract_service_references(config, **common)
    else:
        _, gaps = extract_target_steps(config, origin="yaml", **common)
    return gaps


class OneNodeBudgetPerDocument(unittest.TestCase):
    """The root walk and every script field share one budget (ruling part 1)."""

    def test_three_roots_under_the_budget_are_walked_without_a_gap(self) -> None:
        share = MAX_SERVICE_ACTION_NODES * 3 // 10
        config = {"action": steps(share), "turn_on": steps(share), "turn_off": steps(share)}
        for kind in NODES:
            with self.subTest(kind=kind):
                self.assertEqual(run(kind, config, "switch"), {})

    def test_roots_that_together_exceed_the_budget_stop_with_the_named_gap(self) -> None:
        """Each root alone is under the budget; only a shared budget sees the total."""

        share = MAX_SERVICE_ACTION_NODES * 4 // 10
        config = {"action": steps(share), "turn_on": steps(share), "turn_off": steps(share)}
        for kind, code in NODES.items():
            with self.subTest(kind=kind):
                gaps = run(kind, config, "switch")
                self.assertIn(code, gaps)
                self.assertEqual(set(gaps), {code})

    def test_script_fields_alone_share_the_budget(self) -> None:
        share = MAX_SERVICE_ACTION_NODES * 6 // 10
        config = {"turn_on": steps(share), "turn_off": steps(share)}
        for kind, code in NODES.items():
            with self.subTest(kind=kind):
                self.assertEqual(set(run(kind, config, "switch")), {code})


class TemplateScriptFieldTargets(HelperCase):
    """A target in a template entity's script field is a consumer (ruling part 2)."""

    def test_the_extractor_reads_a_button_press_target(self) -> None:
        found, gaps = extract_target_steps(
            {"press": [{"action": BUTTON_SERVICE, "target": {"area_id": AREA}}]},
            source_type="template", source_id="template[0].button[0]", source_entity_id=None,
            origin="yaml", template_platform="button")
        self.assertEqual([(item.config_path, item.selections) for item in found],
                         [("$.press[0]", (("area", AREA),))])
        self.assertEqual(gaps, {})

    def test_a_yaml_button_press_and_switch_turn_on_target_are_read(self) -> None:
        configuration = (
            "template:\n"
            "  - button:\n      - name: synthetic_button_580\n"
            "        press:\n"
            f"          - action: {BUTTON_SERVICE}\n"
            f"            target:\n              area_id: {AREA}\n"
            "  - switch:\n      - name: synthetic_switch_580\n"
            "        state: \"{{ true }}\"\n"
            "        turn_on:\n"
            "          - action: switch.turn_on\n"
            f"            target:\n              device_id: {DEVICE}\n"
            "        turn_off:\n"
            "          - action: switch.turn_off\n"
        )
        sources = self.collect(None, [], configuration=configuration, options=None)
        self.assertEqual(
            sorted((item.source_id, item.config_path, item.selections, item.origin)
                   for item in sources.target_steps),
            [("template[0].button[0]", "$.press[0]", (("area", AREA),), "yaml"),
             ("template[1].switch[0]", "$.turn_on[0]", (("device", DEVICE),), "yaml")])
        self.assertEqual(sources.target_gaps, {})

    def test_a_ui_switch_helper_turn_on_target_is_read(self) -> None:
        options = switch_options()
        options["turn_on"] = [{"action": "switch.turn_on", "target": {"area_id": AREA}}]
        sources = self.collect([stored_entry(options=options)], [helper_row(entity_id=OTHER_HELPER)])
        helper = [item for item in sources.target_steps if item.source_id.startswith("config_entry.")]
        self.assertEqual([(item.config_path, item.selections, item.source_entity_id) for item in helper],
                         [("$.turn_on[0]", (("area", AREA),), OTHER_HELPER)])

    def test_a_blueprint_section_is_a_named_target_gap(self) -> None:
        configuration = (
            "template:\n  - use_blueprint:\n      path: synthetic/blueprint_580.yaml\n"
            "    action:\n"
            f"      - action: {BUTTON_SERVICE}\n"
            f"        target:\n          area_id: {AREA}\n"
        )
        sources = self.collect(None, [], configuration=configuration, options=None)
        self.assertEqual(sources.target_gaps, {BLUEPRINT_TARGET_GAP: 1})
        self.assertEqual([item.config_path for item in sources.target_steps], ["$.action[0]"])


if __name__ == "__main__":
    unittest.main()
