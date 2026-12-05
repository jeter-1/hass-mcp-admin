"""HAMCP-597 gap 2: a tile's ``toggle`` card feature is a rendered toggle.

Plan-level analysis only: the offline analyzer is called on synthetic
configurations; no gateway, provider or Home Assistant is used.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3_dashboard.models import (  # noqa: E402
    RiskCategory,
    RiskDisposition,
)
from ha_mcp_engineering.f3_dashboard.risk import analyze_dashboard_risk  # noqa: E402


SWITCH = "switch.synthetic_pump"
LIGHT = "light.synthetic_lamp"
# The domains hui-toggle-card-feature renders for (frontend 20261028.4, a67b691a).
RENDERED_TOGGLE_ENTITIES = (
    SWITCH,
    LIGHT,
    "input_boolean.synthetic_flag",
    "fan.synthetic_fan",
    "siren.synthetic_siren",
    "automation.synthetic_rule",
)
LOCK = "lock.synthetic_front_door"
TOGGLE_REASON = "tile_toggle_feature_toggle_control"


def card_risk(card: dict):
    return analyze_dashboard_risk(
        {"views": [{"cards": []}]}, {"views": [{"cards": [card]}]}
    )


def changed(risk):
    return [
        (item.path, item.category, item.reason_code)
        for item in risk.findings
        if item.introduced_or_changed
    ]


class TileToggleFeatureTests(unittest.TestCase):
    def test_a_toggle_feature_on_a_toggle_domain_is_flagged_as_a_warning(self):
        for entity in RENDERED_TOGGLE_ENTITIES:
            with self.subTest(entity=entity):
                risk = card_risk(
                    {"type": "tile", "entity": entity, "features": [{"type": "toggle"}]}
                )
                self.assertEqual(
                    changed(risk),
                    [("/views/0/cards/0/features/0", RiskCategory.TOGGLE, TOGGLE_REASON)],
                )
                self.assertIs(risk.disposition, RiskDisposition.ELEVATED_REVIEW)
                self.assertFalse(risk.manual_review_required)
                self.assertEqual(risk.high_consequence_action_count, 0)

    def test_each_toggle_feature_is_flagged_at_its_own_index(self):
        risk = card_risk(
            {
                "type": "tile",
                "entity": SWITCH,
                "features": [
                    {"type": "toggle"},
                    {"type": "target-temperature"},
                    {"type": "toggle"},
                ],
            }
        )
        self.assertEqual(
            [path for path, _, _ in changed(risk)],
            ["/views/0/cards/0/features/0", "/views/0/cards/0/features/2"],
        )

    def test_the_binding_follows_the_feature_and_the_entity(self):
        def binding(entity, feature):
            risk = card_risk({"type": "tile", "entity": entity, "features": [feature]})
            (finding,) = [item for item in risk.findings if item.introduced_or_changed]
            return finding.semantic_binding_sha256

        base = binding(SWITCH, {"type": "toggle"})
        self.assertNotEqual(base, binding(LIGHT, {"type": "toggle"}))
        self.assertNotEqual(base, binding(SWITCH, {"type": "toggle", "extra": 1}))

    def test_nothing_is_flagged_where_no_toggle_is_rendered(self):
        cases = {
            "other_feature_type": {"type": "tile", "entity": SWITCH, "features": [{"type": "cover-open-close"}]},
            "non_toggle_domain": {"type": "tile", "entity": "sensor.synthetic_temp", "features": [{"type": "toggle"}]},
            "humidifier_not_rendered": {"type": "tile", "entity": "humidifier.synthetic_dry", "features": [{"type": "toggle"}]},
            "entities_card": {"type": "entities", "entity": LIGHT, "features": [{"type": "toggle"}]},
            "custom_card": {"type": "custom:synthetic-card", "entity": SWITCH, "features": [{"type": "toggle"}]},
            "no_entity": {"type": "tile", "features": [{"type": "toggle"}]},
            "no_features": {"type": "tile", "entity": SWITCH},
            "features_not_a_list": {"type": "tile", "entity": SWITCH, "features": {"type": "toggle"}},
            "feature_not_an_object": {"type": "tile", "entity": SWITCH, "features": ["toggle"]},
        }
        for label, card in cases.items():
            with self.subTest(label=label):
                self.assertEqual(changed(card_risk(card)), [])

    def test_a_high_consequence_entity_gets_no_toggle_warning_in_its_place(self):
        risk = card_risk(
            {"type": "tile", "entity": LOCK, "features": [{"type": "toggle"}]}
        )
        reasons = [reason for _, _, reason in changed(risk)]
        self.assertNotIn(TOGGLE_REASON, reasons)
        self.assertIn("interactive_feature_effect_requires_manual_review", reasons)
        self.assertIs(risk.disposition, RiskDisposition.MANUAL_REVIEW_REQUIRED)

    def test_an_unchanged_toggle_feature_is_not_a_new_finding(self):
        card = {"type": "tile", "entity": SWITCH, "features": [{"type": "toggle"}]}
        risk = analyze_dashboard_risk(
            {"views": [{"cards": [card]}]}, {"views": [{"cards": [card]}]}
        )
        self.assertEqual(changed(risk), [])
        self.assertIs(risk.disposition, RiskDisposition.STANDARD_REVIEW)


if __name__ == "__main__":
    unittest.main()
