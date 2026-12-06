"""HAMCP-593 (HA Admin E032 follow-up): lock and switch controls in every
row and card shape, at plan level.

E032 reported that ``create_dashboard_update_plan`` assigned no risk flags to
entities-card rows.  HAMCP-338 (2.6) classified those rows; the beta.16
re-check covered an entity-free markdown view only.  These class tests plan
every entities-row shape (bare id, object, ``toggle-entity`` and
``lock-entity`` rows, a conditional row, an entity-filter card) and the
glance, entity, tile and heading card shapes with a lock and a switch, for an
added card and for a changed one, and check the E031 lock tiles still plan.

Frontend defaults were read at frontend 1ea5f1ab (a later tree than the
a67b691a the risk module cites): the glance item and entity card tap opens
more-info, a heading entity's actions default to ``none``
(hui-entity-heading-badge.ts:28-35), and the tile icon toggles a
DOMAINS_TOGGLE entity and does nothing for a lock
(tile-card-helpers.ts:10-25).  ``NamedGapTests`` pins the shapes this
module does not classify; each is reported, not fixed here, because the
risk module is a protected file.

Every test is plan-only against the offline fake gateway: no plan is
approved or applied and no provider write can occur.  All entity ids are
synthetic.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.f3_dashboard.json_codec import engineering_sha256  # noqa: E402
from test_hamcp337_338_dashboard_risk_rows import (  # noqa: E402
    GLANCE_CARDS,
    LOCK,
    _PlanOnlyHarness,
    background_dashboard,
    insert_cards,
    lock_tile,
    unlock_tile,
)


SWITCH = "switch.synthetic_heater"
SENSOR = "sensor.synthetic_reading_x"
CARD = f"{GLANCE_CARDS}/0"

HIGH = "high_consequence_action"
TOGGLE = "toggle"
DISPLAY = "entity_display_only"
UNKNOWN = "unknown_action_semantics"
CONFIRMED = "confirmation_protected_action"

ROW_REASON = {
    LOCK: (HIGH, "entity_row_control_targets_high_consequence_domain"),
    SWITCH: (TOGGLE, "entity_row_toggle_control"),
}
EXPLICIT_TOGGLE_REASON = {
    LOCK: (HIGH, "toggle_targets_high_consequence_domain"),
    SWITCH: (TOGGLE, "frontend_toggle_action"),
}

# Entities-row shapes: (name, card builder, row location under the card).
ROW_SHAPES = (
    ("bare_id", lambda e: {"type": "entities", "entities": [e]}, "/entities/0"),
    (
        "object",
        lambda e: {"type": "entities", "entities": [{"entity": e}]},
        "/entities/0",
    ),
    (
        "toggle_entity",
        lambda e: {
            "type": "entities",
            "entities": [{"type": "toggle-entity", "entity": e}],
        },
        "/entities/0",
    ),
    (
        "conditional_row",
        lambda e: {
            "type": "entities",
            "entities": [
                {
                    "type": "conditional",
                    "conditions": [{"entity": SENSOR, "state": "on"}],
                    "row": {"entity": e},
                }
            ],
        },
        "/entities/0/row",
    ),
    (
        "entity_filter",
        lambda e: {
            "type": "entity-filter",
            "entities": [e],
            "conditions": [{"condition": "state", "state": "on"}],
        },
        "/entities/0",
    ),
)

# Card shapes that render no control for these entities without an action.
DISPLAY_SHAPES = (
    ("glance_object", lambda e: {"type": "glance", "entities": [{"entity": e}]},
     "/entities/0/entity"),
    ("entity_card", lambda e: {"type": "entity", "entity": e}, "/entity"),
    ("heading_object",
     lambda e: {"type": "heading", "heading": "Synthetic",
                "entities": [{"entity": e}]},
     "/entities/0/entity"),
)

# The same card shapes with an explicit toggle: (name, builder, action path).
EXPLICIT_SHAPES = (
    ("glance_item_tap",
     lambda e: {"type": "glance",
                "entities": [{"entity": e, "tap_action": {"action": "toggle"}}]},
     "/entities/0/tap_action"),
    ("entity_card_tap",
     lambda e: {"type": "entity", "entity": e, "tap_action": {"action": "toggle"}},
     "/tap_action"),
    ("tile_icon_tap",
     lambda e: {"type": "tile", "entity": e,
                "icon_tap_action": {"action": "toggle"}},
     "/icon_tap_action"),
    ("heading_entity_tap",
     lambda e: {"type": "heading", "heading": "Synthetic",
                "entities": [{"entity": e, "tap_action": {"action": "toggle"}}]},
     "/entities/0/tap_action"),
)


class _MatrixHarness(_PlanOnlyHarness):
    async def fresh(self) -> None:
        await self.asyncTearDown()
        await self.asyncSetUp()

    def changed_findings(self, update: dict) -> list[tuple[str, str, str]]:
        """Changed findings as (path hash, category, reason), sorted."""

        return sorted(
            (finding["path_sha256"], finding["category"], finding["reason_code"])
            for finding in self.changed(update)
        )

    def expect(self, *items: tuple[str, str, str]) -> list[tuple[str, str, str]]:
        return sorted(
            (engineering_sha256(f"{CARD}{suffix}"), category, reason)
            for suffix, category, reason in items
        )

    def assert_outcome(
        self, created, stored, update, expected, *, high_count: int
    ) -> None:
        self.assertEqual(self.changed_findings(update), self.expect(*expected))
        self.assertEqual(
            update["risk"]["high_consequence_action_count"], high_count
        )
        categories = {category for _, category, _ in expected}
        self.assertEqual(self.flags(update), categories)
        if categories & {HIGH, TOGGLE}:
            self.assert_elevated(created, stored, update)
        else:
            self.assert_standard(created, stored, update)


class EntitiesRowMatrixTests(_MatrixHarness):
    """Every entities-row shape plans with the lock or switch control flag."""

    async def test_added_rows_carry_the_control_flag(self):
        for name, build, row in ROW_SHAPES:
            for entity in (LOCK, SWITCH):
                with self.subTest(shape=name, entity=entity):
                    await self.fresh()
                    created, stored, update = await self.plan(
                        background_dashboard(0), insert_cards([build(entity)])
                    )
                    category, reason = ROW_REASON[entity]
                    self.assert_outcome(
                        created, stored, update, [(row, category, reason)],
                        high_count=int(entity == LOCK),
                    )

    async def test_changed_rows_carry_the_control_flag(self):
        # The card exists with a sensor row; the edit retargets that row.
        for name, build, row in ROW_SHAPES:
            for entity in (LOCK, SWITCH):
                with self.subTest(shape=name, entity=entity):
                    await self.fresh()
                    created, stored, update = await self.plan(
                        background_dashboard(0, [build(SENSOR)]),
                        [
                            {
                                "operation_id": "retarget-row",
                                "operation": "replace",
                                "path": CARD,
                                "value": build(entity),
                            }
                        ],
                    )
                    category, reason = ROW_REASON[entity]
                    self.assert_outcome(
                        created, stored, update, [(row, category, reason)],
                        high_count=int(entity == LOCK),
                    )

    async def test_row_level_edits_carry_the_control_flag(self):
        # A bare id replaced in place, and an object row's entity key.
        for label, card, path in (
            ("bare_id", {"type": "entities", "entities": [SENSOR]},
             f"{CARD}/entities/0"),
            ("object_entity_key",
             {"type": "entities", "entities": [{"entity": SENSOR}]},
             f"{CARD}/entities/0/entity"),
        ):
            for entity in (LOCK, SWITCH):
                with self.subTest(edit=label, entity=entity):
                    await self.fresh()
                    created, stored, update = await self.plan(
                        background_dashboard(0, [card]),
                        [
                            {
                                "operation_id": "retarget-row",
                                "operation": "replace",
                                "path": path,
                                "value": entity,
                            }
                        ],
                    )
                    category, reason = ROW_REASON[entity]
                    self.assert_outcome(
                        created, stored, update,
                        [("/entities/0", category, reason)],
                        high_count=int(entity == LOCK),
                    )

    async def test_lock_entity_row_is_a_lock_control_whatever_the_entity(self):
        # create-row-element: ``lock-entity`` always renders lock controls.
        for entity in (LOCK, SWITCH):
            with self.subTest(entity=entity):
                await self.fresh()
                created, stored, update = await self.plan(
                    background_dashboard(0),
                    insert_cards([
                        {"type": "entities",
                         "entities": [{"type": "lock-entity", "entity": entity}]}
                    ]),
                )
                self.assert_outcome(
                    created, stored, update,
                    [("/entities/0", HIGH, "entity_row_lock_control")],
                    high_count=1,
                )

    async def test_display_row_types_carry_no_control_flag(self):
        for row_type in ("simple-entity", "sensor-entity"):
            for entity in (LOCK, SWITCH):
                with self.subTest(row_type=row_type, entity=entity):
                    await self.fresh()
                    created, stored, update = await self.plan(
                        background_dashboard(0),
                        insert_cards([
                            {"type": "entities",
                             "entities": [{"type": row_type, "entity": entity}]}
                        ]),
                    )
                    expected = (
                        [("/entities/0/entity", DISPLAY,
                          "high_consequence_entity_is_display_only")]
                        if entity == LOCK
                        else []
                    )
                    self.assert_outcome(
                        created, stored, update, expected, high_count=0
                    )

    async def test_an_unrelated_edit_leaves_existing_rows_unchanged(self):
        for name, build, _ in ROW_SHAPES:
            with self.subTest(shape=name):
                await self.fresh()
                created, stored, update = await self.plan(
                    background_dashboard(0, [build(LOCK), build(SWITCH)]),
                    insert_cards(
                        [{"type": "markdown", "content": "Synthetic note"}],
                        start=2,
                    ),
                )
                self.assertEqual(self.changed(update), [])
                self.assertEqual(update["risk"]["high_consequence_action_count"], 0)
                self.assert_standard(created, stored, update)


class CardShapeMatrixTests(_MatrixHarness):
    """Glance, entity, tile and heading shapes (decision B11 sweep)."""

    async def test_shapes_without_an_action_render_no_control(self):
        for name, build, location in DISPLAY_SHAPES:
            for entity in (LOCK, SWITCH):
                with self.subTest(shape=name, entity=entity):
                    await self.fresh()
                    created, stored, update = await self.plan(
                        background_dashboard(0), insert_cards([build(entity)])
                    )
                    expected = (
                        [(location, DISPLAY,
                          "high_consequence_entity_is_display_only")]
                        if entity == LOCK
                        else []
                    )
                    self.assert_outcome(
                        created, stored, update, expected, high_count=0
                    )

    async def test_lock_tile_icon_default_is_display_only(self):
        # tile-card-helpers.ts:10-17: a lock is not in DOMAINS_TOGGLE, so the
        # icon default is ``none``.
        created, stored, update = await self.plan(
            background_dashboard(0),
            insert_cards([{"type": "tile", "entity": LOCK}]),
        )
        self.assert_outcome(
            created, stored, update,
            [("/entity", DISPLAY, "high_consequence_entity_is_display_only")],
            high_count=0,
        )

    async def test_lock_tile_with_features_requires_manual_review(self):
        created, stored, update = await self.plan(
            background_dashboard(0),
            insert_cards([
                {"type": "tile", "entity": LOCK,
                 "features": [{"type": "lock-commands"}]}
            ]),
        )
        self.assertEqual(
            self.changed_at(update, f"{CARD}/features"), {UNKNOWN}
        )
        self.assertEqual(update["risk"]["disposition"], "manual_review_required")
        self.assertEqual(stored.risk.level.value, "high")

    async def test_explicit_toggles_carry_the_control_flag(self):
        for name, build, action in EXPLICIT_SHAPES:
            for entity in (LOCK, SWITCH):
                with self.subTest(shape=name, entity=entity):
                    await self.fresh()
                    created, stored, update = await self.plan(
                        background_dashboard(0), insert_cards([build(entity)])
                    )
                    category, reason = EXPLICIT_TOGGLE_REASON[entity]
                    self.assertEqual(
                        self.changed_at(update, f"{CARD}{action}"), {category}
                    )
                    (finding,) = [
                        item for item in self.changed(update)
                        if item["category"] == category
                    ]
                    self.assertEqual(finding["reason_code"], reason)
                    self.assertEqual(
                        update["risk"]["high_consequence_action_count"],
                        int(entity == LOCK),
                    )
                    self.assert_elevated(created, stored, update)

    async def test_e031_lock_tiles_still_plan_elevated(self):
        # E031: tiles whose tap performs lock.lock / lock.unlock were refused.
        created, stored, update = await self.plan(
            background_dashboard(0), insert_cards([unlock_tile(), lock_tile()])
        )
        self.assert_elevated(created, stored, update)
        self.assertEqual(
            self.changed_at(update, f"{CARD}/tap_action"), {HIGH, CONFIRMED}
        )
        self.assertEqual(
            self.changed_at(update, f"{GLANCE_CARDS}/1/tap_action"), {HIGH}
        )
        self.assertEqual(update["risk"]["high_consequence_action_count"], 2)


class NamedGapTests(_MatrixHarness):
    """Shapes the risk module does not classify (HAMCP-593 named gaps).

    These pin current behavior so a later change is visible; they do not
    assert that the behavior is correct.  (HAMCP-597 closed the tile toggle
    feature gap; the other shapes below remain open.)
    """

    async def test_switch_tile_icon_default_toggle_is_unclassified(self):
        # Documented HAMCP-345 residual (docs/evidence/hamcp345/README.md):
        # the icon toggles the switch (tile-card-helpers.ts:10-17) but only
        # the valve and group defaults are classified (risk.py
        # _DEFAULT_TOGGLE_HIGH_DOMAINS).
        created, stored, update = await self.plan(
            background_dashboard(0),
            insert_cards([{"type": "tile", "entity": SWITCH}]),
        )
        self.assert_outcome(created, stored, update, [], high_count=0)

    async def test_switch_tile_toggle_feature_is_classified_as_a_toggle(self):
        # HAMCP-597 gap 2 (was a pinned gap): the ``toggle`` card feature
        # renders a switch toggle (hui-toggle-card-feature.ts:38-48) and is
        # now flagged as a toggle at the feature, like any other toggle.
        created, stored, update = await self.plan(
            background_dashboard(0),
            insert_cards([
                {"type": "tile", "entity": SWITCH,
                 "icon_tap_action": {"action": "more-info"},
                 "features": [{"type": "toggle"}]}
            ]),
        )
        self.assertEqual(
            {item["category"] for item in self.changed(update)},
            {"more_info", TOGGLE},
        )
        self.assertEqual(
            self.changed_at(update, f"{CARD}/features/0"), {TOGGLE}
        )
        self.assert_elevated(created, stored, update)

    async def test_bare_lock_id_in_glance_or_heading_has_no_disclosure(self):
        # Gap (disclosure only): the object item is reported display-only,
        # the bare id item is not.  Neither renders a control.
        for card in (
            {"type": "glance", "entities": [LOCK]},
            {"type": "heading", "heading": "Synthetic", "entities": [LOCK]},
        ):
            with self.subTest(card_type=card["type"]):
                await self.fresh()
                created, stored, update = await self.plan(
                    background_dashboard(0), insert_cards([card])
                )
                self.assert_outcome(created, stored, update, [], high_count=0)


if __name__ == "__main__":
    unittest.main()
