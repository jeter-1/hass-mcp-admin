"""HAMCP-910: an action target that cannot be read is a possible consumer.

A label or area change discloses the automations that act on that label or
area. A target that is a template was shown as a digest, matched nothing, and
the plan said "no consumer" and was rated LOW. Such an automation is now a
named gap with a count of its own, and the rating takes its own consequence.
A readable target is decided by the registry: the automation is a consumer when
its call reaches the entity before the change and not after it, or the reverse.

The evidence is the snapshot's ``target_references``. These tests build it with
the shipped dependency scan. Every value is synthetic; no live dependency is
used.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from itertools import product
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.approval_web import _render_review  # noqa: E402
from ha_mcp_engineering.dependency.extraction import target_membership  # noqa: E402
from ha_mcp_engineering.dependency.index import target_keys  # noqa: E402
from ha_mcp_engineering.dependency.models import (  # noqa: E402
    TargetReferences,
    TargetStep,
)
from ha_mcp_engineering.governance.entity_metadata_disclosure import (  # noqa: E402
    KNOWN_COVERAGE_GAPS,
    build_consumer_disclosure,
    consumer_evidence_fingerprint,
)

from tests.hamcp069a_entity_fixtures import (  # noqa: E402
    EntityMetadataServiceTestCase,
    dependency_snapshot,
    registry_entry,
)
from tests.hamcp209_fixtures import (  # noqa: E402
    BLUEPRINT_PATH,
    SYNTHETIC_DEVICE_ID,
    SyntheticHomeAssistant,
    blueprint_source,
    record,
)
from tests.test_hamcp209_fast_dependency_index import (  # noqa: E402
    BLUEPRINT_READER,
    provider_for,
)


GAP = "unreadable_label_area_or_floor_action_target"
NOT_READ = "action_targets_not_read"
TARGET = "binary_sensor.synthetic_door"
TEMPLATE = "{{ states('input_text.synthetic_target') }}"
LABEL, OTHER_LABEL = "synthetic_downstairs", "synthetic_outdoor"
AREA, OTHER_AREA = "synthetic_living_room", "synthetic_garage"
SAME_FLOOR_AREA = "synthetic_hall"
FLOOR, OTHER_FLOOR = "synthetic_ground", "synthetic_attic"
AREA_LABEL, SHARED_LABEL = "synthetic_heated", "synthetic_indoor"
DEVICE = "synthetic_door_sensor"
LABEL_CHANGE = {"labels": [LABEL]}
AREA_CHANGE = {"area_id": AREA}
LABELS = [
    {"label_id": LABEL, "name": "Synthetic downstairs"},
    {"label_id": OTHER_LABEL, "name": "Synthetic outdoor"},
]
AREAS = [
    {"area_id": AREA, "name": "Synthetic living room", "floor_id": FLOOR,
     "labels": [AREA_LABEL, SHARED_LABEL]},
    {"area_id": OTHER_AREA, "name": "Synthetic garage", "labels": [SHARED_LABEL]},
    {"area_id": SAME_FLOOR_AREA, "name": "Synthetic hall", "floor_id": FLOOR},
]
DEFINITIONS = {
    "labels": {item["label_id"]: item for item in LABELS},
    "areas": {item["area_id"]: item for item in AREAS},
}


def call(service: str = "lock.unlock", **fields) -> dict:
    return {"service": service, **fields}


def automation(source_id: str, *actions: dict) -> dict:
    return record(f"automation.{source_id}", {
        "id": source_id,
        "alias": source_id,
        "trigger": [{"platform": "state", "entity_id": "input_select.synthetic_mode"}],
        "action": list(actions),
    })


def unlock_blueprint(path):
    if path != BLUEPRINT_PATH:
        return None, "blueprint_source_unavailable"
    source = blueprint_source()
    source["action"][0]["service"] = "lock.unlock"
    return source, None


class Home(SyntheticHomeAssistant):
    """The synthetic Home Assistant, with the target's own registry row."""

    row: dict = {}
    device: dict = {}

    def registry(self) -> list[dict]:
        return [
            {**item, **self.row} if item["entity_id"] == TARGET else item
            for item in super().registry()
        ]

    def device_registry(self) -> list[dict]:
        return [*super().device_registry(), {"id": DEVICE, "name": "Door", **self.device}]


def home(*automations: dict, failed: tuple[str, ...] = (), row=None, device=None) -> Home:
    ha = Home(list(automations))
    ha.row, ha.device = row or {}, device or {}
    ha.registry_overrides = {
        "config/label_registry/list": LABELS,
        "config/area_registry/list": AREAS,
    }
    ha.registry_failures = {f"config/{kind}_registry/list" for kind in failed}
    return ha


async def scan(ha: SyntheticHomeAssistant, *, batch: bool = True):
    with patch(BLUEPRINT_READER, unlock_blueprint):
        return await provider_for(ha, batch=batch).scan()


def scanned(*actions: dict, **options):
    return asyncio.run(scan(home(automation("synthetic_unlock", *actions), **options)))


def with_references(snapshot, **changes):
    return replace(
        snapshot, target_references=replace(snapshot.target_references, **changes)
    )


def without_row(snapshot):
    """The same scan, where the entity has no row in the entity registry."""

    membership = snapshot.target_references.membership
    return with_references(snapshot, membership=replace(membership, entities={
        key: value for key, value in membership.entities.items() if key != TARGET
    }))


def disclose(change: dict, snapshot, **row) -> dict:
    current = registry_entry(TARGET, **row)
    return build_consumer_disclosure(
        snapshot,
        entity_id=TARGET,
        current=current,
        final={**current, **change},
        reference_definitions=DEFINITIONS,
    )


class DisclosureTests(unittest.TestCase):
    def assert_possible(self, disclosure: dict, count: int = 1) -> None:
        self.assertEqual(disclosure.get("possible_consumer_count"), count)
        self.assertIn(GAP, disclosure["coverage_gaps"])
        self.assertEqual(disclosure["strongest_physical_consequence"], "safety_critical")
        # Never listed as a proven consumer.
        self.assertEqual(disclosure["consumers"], [])
        self.assertEqual(disclosure["consumer_count"], 0)
        self.assertIs(disclosure["coverage_complete"], False)

    def assert_unaffected(self, disclosure: dict) -> None:
        self.assertNotIn("possible_consumer_count", disclosure)
        self.assertEqual(disclosure["coverage_gaps"], sorted(KNOWN_COVERAGE_GAPS))
        self.assertEqual(disclosure["consumer_count"], 0)
        self.assertEqual(disclosure["strongest_physical_consequence"], "none")

    def assert_rows(self, rows) -> None:
        """Each row: the action, then whether a label and an area change count it."""

        for action, label, area in rows:
            snapshot = scanned(action)
            for change, counts in ((LABEL_CHANGE, label), (AREA_CHANGE, area)):
                with self.subTest(action=action, change=change):
                    check = self.assert_possible if counts else self.assert_unaffected
                    check(disclose(change, snapshot))

    def test_each_unreadable_target_counts_for_the_changes_it_can_follow(self):
        self.assert_rows(
            (call(**{field: value}), label, area)
            for field in ("target", "data", "data_template")
            for value, label, area in (
                # An area carries labels, so a label matters for both changes.
                ({"label_id": TEMPLATE}, True, True),
                ({"label_id": [OTHER_LABEL, TEMPLATE]}, True, True),
                # An entity's label never changes its area.
                ({"area_id": TEMPLATE}, False, True),
                ({"floor_id": TEMPLATE}, False, True),
                (TEMPLATE, True, True),
                (["synthetic"], True, True),
            )
        )

    def test_an_unreadable_part_that_is_no_membership_target_does_not_count(self):
        self.assert_rows((
            (call(target={"device_id": TEMPLATE}), False, False),
            (call(target={"entity_id": TEMPLATE}), False, False),
            (call("light.turn_on", target={"entity_id": "light.synthetic_kitchen"},
                  data={"brightness": TEMPLATE}), False, False),
            (call(target={"device_id": SYNTHETIC_DEVICE_ID,
                          "exclude": {"label_id": TEMPLATE}}), False, False),
            (call(target={"device_id": SYNTHETIC_DEVICE_ID, "exclude": 5}), False, False),
        ))

    def test_an_unreadable_exclude_counts_when_the_call_reaches_the_entity(self):
        for exclude in ({"label_id": TEMPLATE}, TEMPLATE, 5):
            # Reached before and after; after only; before only.
            for target, row, change in (
                ({"device_id": DEVICE}, {}, LABEL_CHANGE),
                ({"device_id": DEVICE}, {}, AREA_CHANGE),
                ({"floor_id": FLOOR}, {}, AREA_CHANGE),
                ({"floor_id": FLOOR}, {"area_id": AREA}, {"area_id": OTHER_AREA}),
            ):
                with self.subTest(exclude=exclude, target=target, change=change):
                    row = {"device_id": DEVICE, **row}
                    snapshot = scanned(call(target={**target, "exclude": exclude}), row=row)
                    self.assert_possible(disclose(change, snapshot, **row))

    def test_a_readable_target_that_does_not_match_changes_nothing(self):
        self.assert_rows((
            (call(target={"label_id": OTHER_LABEL}), False, False),
            (call(data={"label_id": OTHER_LABEL}), False, False),
            (call(target={"area_id": OTHER_AREA}), False, False),
            (call(data={"area_id": OTHER_AREA}), False, False),
            (call(target={"device_id": SYNTHETIC_DEVICE_ID}), False, False),
            (call(target={"floor_id": OTHER_FLOOR}), False, False),
            (call(target={"label_id": "synthetic_nowhere"}), False, False),
            # Home Assistant takes the target's label, not the one in data.
            (call(data={"label_id": TEMPLATE}, target={"label_id": OTHER_LABEL}), False, False),
        ))

    def test_a_nested_call_is_found(self):
        self.assert_rows((
            ({"choose": [{"conditions": [], "sequence": [call(target={"label_id": TEMPLATE})]}]},
             True, True),
        ))

    def test_a_readable_target_that_matches_is_a_proven_consumer_only(self):
        for change, target in (
            (LABEL_CHANGE, {"label_id": LABEL}),
            (LABEL_CHANGE, {"label_id": LABEL, "exclude": {"area_id": AREA}}),
            (AREA_CHANGE, {"area_id": AREA}),
        ):
            with self.subTest(target=target):
                disclosure = disclose(change, scanned(call(target=target)))
                self.assertEqual(disclosure["consumer_count"], 1)
                self.assertEqual(disclosure["strongest_physical_consequence"], "safety_critical")
                self.assertNotIn("possible_consumer_count", disclosure)
                self.assertNotIn(GAP, disclosure["coverage_gaps"])

    def reached(self, target: dict, before: dict, change: dict, *, field="target",
                row: dict | None = None, device: dict | None = None) -> list[str]:
        """The references under which the one automation is a proven consumer."""

        row = {**before, **(row or {})}
        snapshot = scanned(call(**{field: target}), row=row, device=device)
        disclosure = disclose(change, snapshot, **row)
        self.assertNotIn("possible_consumer_count", disclosure)
        self.assertEqual(disclosure["coverage_gaps"], sorted(KNOWN_COVERAGE_GAPS))
        self.assertEqual(
            disclosure["strongest_physical_consequence"],
            "safety_critical" if disclosure["consumers"] else "none",
        )
        for item in disclosure["consumers"]:
            self.assertEqual(item["source_id"], "synthetic_unlock")
            self.assertEqual(item["source_entity_id"], "automation.synthetic_unlock")
            # A call with an id in its data is a profile that is not complete.
            self.assertEqual(item["outcome"], "exact" if field == "target" else "opaque")
        return [f'{item["via"]} {item["reference"]}' for item in disclosure["consumers"]]

    def test_an_area_change_reaches_a_label_or_floor_of_the_old_or_the_new_area(self):
        none = {"area_id": None}
        old, new = {"area_id": AREA}, {"area_id": OTHER_AREA}
        found, left = f"target_membership area:{AREA}", f"target_membership area:{OTHER_AREA}"
        for name, target, before, change, expected in (
            ("label of the new area", {"label_id": AREA_LABEL}, new, old, [found]),
            ("label of the old area", {"label_id": AREA_LABEL}, old, new, [found]),
            ("label of the only area, set", {"label_id": AREA_LABEL}, none, old, [found]),
            ("label of the only area, cleared", {"label_id": AREA_LABEL}, old, none, [found]),
            ("label of another area", {"label_id": OTHER_LABEL}, old, new, []),
            ("the same label on both areas", {"label_id": SHARED_LABEL}, old, new, []),
            ("floor of the new area", {"floor_id": FLOOR}, new, old, [found]),
            ("floor of the old area", {"floor_id": FLOOR}, old, new, [found]),
            ("the same floor", {"floor_id": FLOOR}, old, {"area_id": SAME_FLOOR_AREA}, []),
            ("another floor", {"floor_id": OTHER_FLOOR}, old, new, []),
            ("excluded in the new area", {"label_id": SHARED_LABEL,
             "exclude": {"area_id": OTHER_AREA}}, old, new, [found]),
            ("excluded in the old area", {"label_id": SHARED_LABEL,
             "exclude": {"area_id": AREA}}, old, new, [left]),
            ("excluded in both areas", {"label_id": AREA_LABEL,
             "exclude": {"area_id": AREA}}, new, old, []),
            ("excluded in the area it leaves for none", {"label_id": LABEL,
             "exclude": {"area_id": AREA}}, {**old, "labels": [LABEL]}, none, [found]),
            ("excluded itself", {"label_id": AREA_LABEL,
             "exclude": {"entity_id": TARGET.upper()}}, new, old, []),
            ("another entity excluded", {"label_id": AREA_LABEL,
             "exclude": {"entity_id": "lock.synthetic_door"}}, new, old, [found]),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.reached(target, before, change), expected)

    def test_a_label_change_reaches_an_id_wherever_the_call_names_it(self):
        both = {"labels": [LABEL, OTHER_LABEL]}
        found, other = (f"target_membership label:{item}" for item in (LABEL, OTHER_LABEL))
        for name, target, before, change, expected in (
            ("added", {"label_id": LABEL}, {}, LABEL_CHANGE, [found]),
            ("removed", {"label_id": LABEL}, {"labels": [LABEL]}, {"labels": []}, [found]),
            ("another one", {"label_id": OTHER_LABEL}, {}, LABEL_CHANGE, []),
            ("kept", {"label_id": OTHER_LABEL}, {"labels": [OTHER_LABEL]}, both, []),
            ("two of two", {"label_id": [LABEL, OTHER_LABEL]}, {}, both, [found, other]),
            ("one of two", {"label_id": [LABEL, OTHER_LABEL]}, {"labels": [LABEL]}, both, []),
            ("reached by its area as well", {"label_id": LABEL, "area_id": AREA},
             {"area_id": AREA}, LABEL_CHANGE, []),
            ("excluded by the label", {"area_id": AREA, "exclude": {"label_id": LABEL}},
             {"area_id": AREA}, LABEL_CHANGE, [found]),
            # Home Assistant compares the id as written: this is another label.
            ("another label excluded, in capitals",
             {"area_id": AREA, "exclude": {"label_id": LABEL.upper()}},
             {"area_id": AREA}, LABEL_CHANGE, []),
            ("excluded by either of two", {"area_id": AREA, "exclude": {"label_id": LABEL}},
             {"area_id": AREA}, both, [found]),
            ("excluded by the other of two",
             {"area_id": AREA, "exclude": {"label_id": OTHER_LABEL}},
             {"area_id": AREA}, both, [other]),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.reached(target, before, change, field="data"), expected)

    def test_a_label_and_an_area_changed_in_one_plan(self):
        change = {**LABEL_CHANGE, **AREA_CHANGE}
        # A floor whose id is also the id of the changed label is no label.
        same_id = {"labels": [FLOOR], **AREA_CHANGE}
        for target, change, expected in (
            ({"label_id": LABEL}, change, [f"target_membership label:{LABEL}"]),
            ({"floor_id": FLOOR}, change, [f"target_membership area:{AREA}"]),
            ({"floor_id": FLOOR}, same_id, [f"target_membership area:{AREA}"]),
        ):
            with self.subTest(target=target, change=change):
                self.assertEqual(self.reached(target, {}, change, field="data"), expected)

    def test_an_area_taken_from_the_device(self):
        row, device = {"device_id": DEVICE}, {"area_id": AREA}
        for name, change, expected in (
            # The entity leaves the area of its device, or only names it.
            ("another area", {"area_id": OTHER_AREA}, [f"target_membership area:{OTHER_AREA}"]),
            ("the same area", {"area_id": AREA}, []),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.reached({"label_id": AREA_LABEL}, {}, change, row=row, device=device),
                    expected,
                )

    def test_a_hidden_or_a_category_entity(self):
        # Home Assistant expands a floor, or a label of an area, to entities
        # that are neither hidden nor of a category; a label of the entity
        # itself reaches one with a category.
        floor, label = {"floor_id": FLOOR}, {"label_id": LABEL}
        category, hidden = {"entity_category": "diagnostic"}, {"hidden_by": "user"}
        found = f"target_membership area:{AREA}"
        for name, target, row, change, expected in (
            ("a floor and a category", floor, category, AREA_CHANGE, []),
            ("a floor and a hidden entity", floor, hidden, AREA_CHANGE, []),
            ("its label and a category", label, category, LABEL_CHANGE,
             [f"target_membership label:{LABEL}"]),
            ("its label and a hidden entity", label, hidden, LABEL_CHANGE, []),
            # An exclude block takes out a hidden entity and one of a category.
            ("its label, but its area excluded", {**label, "exclude": {"area_id": AREA}},
             {**category, "area_id": AREA}, LABEL_CHANGE, []),
            # The plan's own hidden state decides on each side of the change.
            ("shown by the same plan", floor, hidden, {**AREA_CHANGE, "hidden_by": None}, [found]),
            ("hidden by the same plan", floor, {}, {**AREA_CHANGE, "hidden_by": "user"}, []),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.reached(target, {}, change, field="data", row=row), expected)

    def test_a_target_the_hidden_state_decides_names_the_plan_s_own_label(self):
        self.assertEqual(
            self.reached({"floor_id": FLOOR}, {"area_id": AREA},
                         {**LABEL_CHANGE, "hidden_by": "user"}),
            [f"target_membership label:{LABEL}"],
        )
        # A change of only the hidden state is not a membership change.
        self.assertEqual(
            disclose({"hidden_by": "user"}, None, area_id=AREA)["membership_changed"], False)

    def test_a_consumer_shown_by_its_own_target_is_not_shown_twice(self):
        for target, change in (({"label_id": LABEL}, LABEL_CHANGE), ({"area_id": AREA}, AREA_CHANGE)):
            with self.subTest(target=target):
                (shown,) = self.reached(target, {}, change)
                self.assertTrue(shown.startswith("action_target "))

    def test_no_id_of_the_step_or_the_registry_is_shown(self):
        row = {"area_id": OTHER_AREA, "device_id": DEVICE}
        disclosure = disclose(AREA_CHANGE, scanned(
            call(data={"floor_id": FLOOR, "label_id": OTHER_LABEL}), row=row), **row)
        self.assertEqual(disclosure["consumer_count"], 1)
        for value in (FLOOR, OTHER_LABEL, DEVICE, AREA_LABEL, SHARED_LABEL):
            self.assertNotIn(value, repr(disclosure))

    def test_a_label_whose_registry_read_failed_is_still_a_consumer(self):
        snapshot = scanned(call(target={"label_id": OTHER_LABEL}), failed=("label",))
        self.assertIn("redacted_sha256:", snapshot.automation_action_profiles[0].effect_targets[0])
        disclosure = disclose({"labels": [OTHER_LABEL]}, snapshot)
        self.assertEqual(disclosure["consumers"][0]["reference"], f"label:{OTHER_LABEL}")
        self.assertEqual(disclosure["strongest_physical_consequence"], "safety_critical")

    def test_a_label_change_of_an_entity_without_a_registry_row(self):
        snapshot = scanned(call(data={"label_id": LABEL}))
        bare = with_references(snapshot, membership=replace(
            snapshot.target_references.membership, entities={}))
        disclosure = disclose(LABEL_CHANGE, bare)
        self.assertEqual(disclosure["consumers"][0]["reference"], f"label:{LABEL}")
        self.assertNotIn("possible_consumer_count", disclosure)

    def test_a_failed_registry_makes_an_area_change_undecidable(self):
        targets = {"label": {"label_id": OTHER_LABEL}, "area": {"area_id": OTHER_AREA},
                   "floor": {"floor_id": FLOOR}}
        for selected, target in targets.items():
            snapshot = scanned(call(target=target))
            self.assertEqual(set(snapshot.target_references.registries.values()), {"read"})
            for kind in ("entity", "device", "area"):
                for status in ("failed", "invalid", "oversized"):
                    with self.subTest(selected=selected, kind=kind, status=status):
                        broken = with_references(snapshot, registries={
                            **snapshot.target_references.registries, kind: status,
                        })
                        self.assert_possible(disclose(AREA_CHANGE, broken))
                        # A label change is still decided by the label itself.
                        self.assert_unaffected(disclose(LABEL_CHANGE, broken))

    def test_a_failed_registry_read_in_a_real_scan(self):
        for kind in ("device", "area"):
            with self.subTest(kind=kind):
                snapshot = scanned(call(target={"label_id": OTHER_LABEL}), failed=(kind,))
                self.assertEqual(snapshot.target_references.registries[kind], "failed")
                self.assert_possible(disclose(AREA_CHANGE, snapshot))

    def test_an_entity_without_a_registry_row_makes_an_area_change_undecidable(self):
        snapshot = scanned(call(target={"label_id": OTHER_LABEL}))
        self.assertIn(TARGET, snapshot.target_references.membership.entities)
        broken = without_row(snapshot)
        self.assert_possible(disclose(AREA_CHANGE, broken))
        self.assert_unaffected(disclose(LABEL_CHANGE, broken))

    def test_a_failed_registry_does_not_count_a_step_without_a_membership_target(self):
        snapshot = scanned(call(target={"device_id": SYNTHETIC_DEVICE_ID}), failed=("area",))
        self.assertEqual(snapshot.target_references.registries["area"], "failed")
        self.assert_unaffected(disclose(AREA_CHANGE, snapshot))

    def check(self, target, change, row, *, possible, failed=(), no_row=False):
        snapshot = scanned(call(target=target), row=row, failed=failed)
        if no_row:
            snapshot = without_row(snapshot)
        disclosure = disclose(change, snapshot, **row)
        (self.assert_possible if possible else self.assert_unaffected)(disclosure)

    def test_an_exclude_the_change_decides_counts_where_the_entity_has_no_row(self):
        row = {"device_id": DEVICE}
        for exclude, change in (
            ({"area_id": AREA}, AREA_CHANGE), ({"floor_id": FLOOR}, AREA_CHANGE),
            ({"label_id": AREA_LABEL}, AREA_CHANGE), ({"label_id": LABEL}, LABEL_CHANGE),
            ({"label_id": TEMPLATE}, AREA_CHANGE), ({"label_id": TEMPLATE}, LABEL_CHANGE),
            (5, LABEL_CHANGE),
        ):
            with self.subTest(exclude=exclude, change=change):
                self.check({"device_id": DEVICE, "exclude": exclude}, change, row,
                           possible=True, no_row=True)
        # What the change cannot decide stays out.
        for exclude, change in (
            ({"entity_id": "lock.synthetic_door"}, AREA_CHANGE),
            ({"label_id": OTHER_LABEL}, LABEL_CHANGE), ({"area_id": AREA}, LABEL_CHANGE),
            ({"label_id": LABEL.upper()}, LABEL_CHANGE),
        ):
            with self.subTest(exclude=exclude, change=change):
                self.check({"device_id": DEVICE, "exclude": exclude}, change, row,
                           possible=False, no_row=True)

    def test_a_diagnostic_entity_without_a_row_whose_label_and_own_area_are_in_one_call(self):
        # An area or a floor does not reach a diagnostic entity, its label does.
        row = {"area_id": AREA, "entity_category": "diagnostic"}
        for field, own in product(("target", "data"), ({"area_id": AREA}, {"floor_id": FLOOR})):
            snapshot = scanned(call(**{field: {"label_id": LABEL, **own}}), row=row)
            for known in (snapshot, without_row(snapshot)):
                with self.subTest(field=field, own=own, row=known is snapshot):
                    disclosure = disclose(LABEL_CHANGE, known, **row)
                    self.assertEqual(
                        [item["reference"] for item in disclosure["consumers"]],
                        [f"label:{LABEL}"])
                    self.assertNotIn("possible_consumer_count", disclosure)
                    self.assertEqual(
                        disclosure["strongest_physical_consequence"], "safety_critical")

    def test_an_excluded_area_with_the_id_of_the_changed_label_decides_nothing(self):
        for kind, counts in (("label_id", True), ("area_id", False), ("floor_id", False)):
            with self.subTest(kind=kind):
                self.check({"device_id": DEVICE, "exclude": {kind: LABEL}}, LABEL_CHANGE,
                           {"device_id": DEVICE}, possible=counts, no_row=True)

    def test_a_failed_label_registry_alone_makes_nothing_undecidable(self):
        for target in ({"area_id": OTHER_AREA}, {"floor_id": OTHER_FLOOR},
                       {"label_id": OTHER_LABEL}):
            with self.subTest(target=target):
                self.check(target, AREA_CHANGE, {}, possible=False, failed=("label",))

    def test_a_row_without_a_device_proves_nothing_when_the_registry_was_not_read(self):
        snapshot = scanned(call(target={"device_id": TEMPLATE, "exclude": {"area_id": AREA}}))
        self.assertIn(TARGET, snapshot.target_references.membership.entities)
        self.assert_unaffected(disclose(AREA_CHANGE, snapshot))
        self.assert_possible(disclose(AREA_CHANGE, with_references(snapshot, registries={
            **snapshot.target_references.registries, "entity": "failed"})))

    def test_a_label_and_the_hidden_state_changed_with_a_failed_registry(self):
        row, hidden = {"area_id": AREA}, {**LABEL_CHANGE, "hidden_by": "user"}
        target = {"floor_id": FLOOR}
        self.assertEqual(self.reached(target, row, hidden), [f"target_membership label:{LABEL}"])
        self.check(target, hidden, row, possible=True, failed=("area",))
        self.check(target, LABEL_CHANGE, row, possible=False, failed=("area",))

    def test_a_templated_device_counts_when_the_rest_of_the_change_decides(self):
        hidden = {**LABEL_CHANGE, "hidden_by": "user"}
        row = {"device_id": DEVICE}
        for exclude, change in (
            ({"area_id": AREA}, AREA_CHANGE), ({"label_id": LABEL}, LABEL_CHANGE),
            ({"label_id": TEMPLATE}, LABEL_CHANGE), ({}, hidden),
        ):
            target = {"device_id": TEMPLATE, **({"exclude": exclude} if exclude else {})}
            with self.subTest(exclude=exclude, change=change):
                self.check(target, change, row, possible=True)
                # No device id reaches an entity that has no device ...
                self.check(target, change, {}, possible=False)
                # ... but without its row nobody knows that it has none.
                self.check(target, change, {}, possible=True, no_row=True)
        for exclude, change in (
            ({}, LABEL_CHANGE), ({}, AREA_CHANGE), ({"label_id": OTHER_LABEL}, LABEL_CHANGE),
            ({"entity_id": TARGET}, AREA_CHANGE),
            # Hidden before and after.
            ({}, {**LABEL_CHANGE, "hidden_by": "integration"}),
        ):
            hidden_row = {**row, "hidden_by": "user"} if "hidden_by" in change else row
            with self.subTest(exclude=exclude, change=change):
                self.check({"device_id": TEMPLATE, "exclude": exclude}, change, hidden_row,
                           possible=False)

    def test_a_templated_area_or_floor_and_an_exclude_of_the_changed_label(self):
        for kind in ("area_id", "floor_id"):
            for exclude, counts in (
                ({"label_id": LABEL}, True), ({"label_id": TEMPLATE}, True), (5, True),
                ({"label_id": OTHER_LABEL}, False), ({"area_id": AREA}, False),
            ):
                with self.subTest(kind=kind, exclude=exclude):
                    self.check({kind: TEMPLATE, "exclude": exclude}, LABEL_CHANGE,
                               {"area_id": AREA}, possible=counts)

    def test_registries_that_were_not_needed_are_no_failure(self):
        snapshot = scanned(call(target={"entity_id": "lock.synthetic_door"}))
        self.assertEqual(snapshot.target_references.registries["area"], "not_read")
        self.assert_unaffected(disclose(AREA_CHANGE, snapshot))

    def test_target_references_that_are_missing_count_every_automation(self):
        snapshot = asyncio.run(scan(home(
            automation("synthetic_a", call(target={"entity_id": "lock.synthetic_door"})),
            automation("synthetic_b", call("light.turn_on",
                                           target={"entity_id": "light.synthetic_kitchen"})),
        )))
        for change in (LABEL_CHANGE, AREA_CHANGE):
            with self.subTest(change=change):
                self.assert_unaffected(disclose(change, snapshot))
                disclosure = disclose(change, replace(snapshot, target_references=None))
                self.assert_possible(disclosure, 2)
                self.assertIn(NOT_READ, disclosure["coverage_gaps"])

    def test_a_gap_of_the_target_index_is_named_and_not_rated(self):
        snapshot = with_references(
            scanned(call(target={"label_id": OTHER_LABEL})),
            gaps={"target_reference_limit_exceeded": 3},
        )
        disclosure = disclose(LABEL_CHANGE, snapshot)
        self.assertEqual(disclosure["coverage_gaps"], sorted(
            {*KNOWN_COVERAGE_GAPS, "target_reference_limit_exceeded"}))
        self.assertNotIn("possible_consumer_count", disclosure)
        self.assertEqual(disclosure["strongest_physical_consequence"], "none")

    def test_only_automations_are_searched(self):
        snapshot = scanned(call(target={"label_id": OTHER_LABEL}))
        for source_type, origin in (
            ("script", "yaml"), ("template", "yaml"), ("script", "script_reader"),
            ("script", "automation"), ("automation", "yaml"),
        ):
            with self.subTest(source_type=source_type, origin=origin):
                other = TargetStep(
                    source_type=source_type, source_id="synthetic_unlock",
                    source_entity_id=None, config_path="sequence[0]",
                    dynamic=("target_templated",), origin=origin,
                )
                self.assert_unaffected(
                    disclose(LABEL_CHANGE, with_references(snapshot, steps=(other,))))

    def test_a_name_change_reports_no_possible_consumer(self):
        disclosure = disclose({"name": "Synthetic"}, scanned(call(target=TEMPLATE)))
        self.assertNotIn("possible_consumer_count", disclosure)
        self.assertEqual(disclosure["coverage_gaps"], [])
        self.assertEqual(disclosure["strongest_physical_consequence"], "none")

    def test_the_step_and_the_profile_name_the_same_automation(self):
        # The rating takes the automation's own consequence, found by its id.
        loaded = {
            "id": "synthetic_blueprint",
            "trigger": [{"platform": "state", "entity_id": "binary_sensor.synthetic_motion"}],
            "action": [call(target={"label_id": TEMPLATE})],
        }
        stored = {
            "id": "synthetic_blueprint",
            "alias": "Synthetic blueprint",
            "use_blueprint": {"path": BLUEPRINT_PATH, "input": {
                "motion_entity": "binary_sensor.synthetic_motion",
                "light_target": {"label_id": TEMPLATE},
            }},
        }
        blueprint = record("automation.synthetic_blueprint", stored,
                           loaded=loaded, blueprint=BLUEPRINT_PATH)
        for name, item, batch in (
            ("loaded blueprint", blueprint, True),
            ("stored blueprint", blueprint, False),
        ):
            with self.subTest(name=name):
                snapshot = asyncio.run(scan(home(item), batch=batch))
                (step,) = snapshot.target_references.steps
                (profile,) = snapshot.automation_action_profiles
                self.assertEqual(step.source_id, profile.source_id)
                self.assert_possible(disclose(LABEL_CHANGE, snapshot))

    def rated(self, *consequences: str) -> dict:
        """One automation per consequence, each with two unreadable targets."""

        snapshot = asyncio.run(scan(home(*(
            automation(f"synthetic_{index}", call(target={"label_id": TEMPLATE}),
                       call(target=TEMPLATE))
            for index in range(len(consequences))
        ))))
        for profile, consequence in zip(snapshot.automation_action_profiles, consequences):
            object.__setattr__(profile, "physical_consequence", consequence)
        return disclose(LABEL_CHANGE, snapshot)

    def test_the_count_is_of_automations_and_the_rating_is_their_own(self):
        for consequences, strongest in (
            (("none",), "none"),
            (("none", "indirect"), "indirect"),
            (("indirect", "direct", "none"), "direct"),
            (("synthetic",), "unknown"),
        ):
            with self.subTest(consequences=consequences):
                disclosure = self.rated(*consequences)
                self.assertEqual(disclosure["possible_consumer_count"], len(consequences))
                self.assertEqual(disclosure["strongest_physical_consequence"], strongest)

    def test_a_step_without_a_profile_has_an_unknown_consequence(self):
        snapshot = replace(
            scanned(call(target={"label_id": TEMPLATE})), automation_action_profiles=[])
        disclosure = disclose(LABEL_CHANGE, snapshot)
        self.assertEqual(disclosure["possible_consumer_count"], 1)
        self.assertEqual(disclosure["strongest_physical_consequence"], "unknown")

    def test_a_possible_consumer_never_lowers_a_proven_one(self):
        snapshot = asyncio.run(scan(home(
            automation("synthetic_a", call(target={"label_id": LABEL})),
            automation("synthetic_b", call("light.turn_on", target={"label_id": TEMPLATE})),
        )))
        disclosure = disclose(LABEL_CHANGE, snapshot)
        self.assertEqual([item["source_id"] for item in disclosure["consumers"]], ["synthetic_a"])
        self.assertEqual(disclosure["possible_consumer_count"], 1)
        self.assertEqual(disclosure["strongest_physical_consequence"], "safety_critical")

    def test_an_automation_that_is_listed_is_not_counted_again(self):
        whole = call(data={"label_id": LABEL}, target=TEMPLATE)
        both = call(target={"label_id": [LABEL, TEMPLATE]})
        proven, unread = call(target={"label_id": LABEL}), call(target=TEMPLATE)
        other = automation("synthetic_b", call("light.turn_on", target={"label_id": TEMPLATE}))
        for actions, listed in (([whole], 0), ([both], 1), ([proven, unread], 1), ([unread], 0)):
            for more, extra in (((), 0), ((other,), 1)):
                with self.subTest(actions=actions, extra=extra):
                    disclosure = disclose(LABEL_CHANGE, asyncio.run(scan(home(
                        automation("synthetic_a", *actions), *more))))
                    self.assertEqual(
                        [item["source_id"] for item in disclosure["consumers"]],
                        ["synthetic_a"] * listed)
                    self.assertEqual(
                        disclosure.get("possible_consumer_count"), (1 - listed + extra) or None)
                    self.assertIn(GAP, disclosure["coverage_gaps"])
                    self.assertEqual(
                        disclosure["strongest_physical_consequence"], "safety_critical")

    def test_a_consumer_of_another_kind_takes_nothing_from_the_count(self):
        # A blueprint's own label use is listed under the automation's id; a
        # template with the same id is something else.
        snapshot = scanned(call(target=TEMPLATE))
        for source_type, count in (("blueprint", None), ("automation", None), ("template", 1)):
            with self.subTest(source_type=source_type):
                disclosure = disclose(LABEL_CHANGE, replace(snapshot, obligations=[SimpleNamespace(
                    context_provenance=("entity_set_producer:label_entities",),
                    literal_selectors=(LABEL,), source_type=source_type,
                    source_id="synthetic_unlock", source_entity_id=None, outcome="exact",
                )]))
                self.assertEqual(disclosure["consumer_count"], 1)
                self.assertEqual(disclosure.get("possible_consumer_count"), count)
                self.assertIn(GAP, disclosure["coverage_gaps"])

    def test_the_fingerprint_binds_the_gap_and_the_count(self):
        prints = [
            consumer_evidence_fingerprint(self.rated(*(["none"] * count))) for count in range(3)
        ]
        self.assertEqual(len(set(prints)), 3)

    def test_an_unrelated_automation_leaves_the_fingerprint_alone(self):
        # The entity has no device. A template alone needs no area registry;
        # the new automation makes the scan read it.
        for target in ({"label_id": TEMPLATE}, {"device_id": TEMPLATE}):
            items = [automation("synthetic_a", call(target=target))]
            before = asyncio.run(scan(home(*items)))
            items.append(automation("synthetic_b", call(target={"area_id": OTHER_AREA})))
            after = asyncio.run(scan(home(*items)))
            self.assertNotEqual(
                before.target_references.fingerprint, after.target_references.fingerprint)
            self.assertEqual(before.target_references.registries["area"], "not_read")
            self.assertEqual(after.target_references.registries["area"], "read")
            for change in (LABEL_CHANGE, AREA_CHANGE, {**LABEL_CHANGE, "hidden_by": "user"}):
                with self.subTest(target=target, change=change):
                    self.assertEqual(*(
                        consumer_evidence_fingerprint(disclose(change, snapshot))
                        for snapshot in (before, after)
                    ))

    def test_without_such_a_target_the_fingerprint_is_the_one_of_beta_25(self):
        # Literals written by the code before this change: a stored plan
        # without an unreadable target is still current after the upgrade.
        for name, (change, target) in UNCHANGED.items():
            with self.subTest(name=name):
                disclosure = disclose(change, scanned(call(target=target)))
                self.assertEqual(consumer_evidence_fingerprint(disclosure), BEFORE[name])


UNCHANGED = {
    "label_match": (LABEL_CHANGE, {"label_id": LABEL}),
    "label_other": (LABEL_CHANGE, {"label_id": OTHER_LABEL}),
    "area_match": (AREA_CHANGE, {"area_id": AREA}),
    "area_other": (AREA_CHANGE, {"area_id": OTHER_AREA}),
    "entity_template": (LABEL_CHANGE, {"entity_id": TEMPLATE}),
    "name": ({"name": "Synthetic"}, {"label_id": TEMPLATE}),
}
# GENERATED by the code before this change (see the test above).
BEFORE = {
    "label_match": "72b6f430c8e2d80b485e21b2c8d8edbe05e266883d19aa3fd304a9f1ee7abefd",
    "label_other": "9e481ae04b3b543c4ddb5b811224feaec5874046477e7a6b2e4e170f5c9d9853",
    "area_match": "65182b510de759ac8b256772e15890c600b3237ca821bbcd2207a8595f7126a7",
    "area_other": "16c0887f0bf8b31569188f384e3237aa07137c92af1c207a31e84cba7dcd0923",
    "entity_template": "9e481ae04b3b543c4ddb5b811224feaec5874046477e7a6b2e4e170f5c9d9853",
    "name": "75000fdaafe995c21bea0090678e9e8936bf7d7f753a053fd73be2fe22b190e0",
}


PARENT = "synthetic_door_hub"
KINDS = ("device", "area", "floor", "label")
IDS = {
    "device": (DEVICE, PARENT),
    "area": (AREA, OTHER_AREA),
    "floor": (FLOOR, OTHER_FLOOR),
    "label": (LABEL, OTHER_LABEL, AREA_LABEL),
}
EVERY_ID = tuple((kind, item) for kind in KINDS for item in IDS[kind])
UNREAD_TARGET = ("target_templated", "data_templated", "malformed")
UNREAD_EXCLUDE = ("exclude_templated", "exclude_malformed")


class TableTests(unittest.TestCase):
    """Every shape of a call against every kind of entity, change and failed read.

    What is true comes from ``target_keys`` on the registry that was read in
    full, with each value a template could have, and never from the conditions
    of the rule under test. One value at a time is enough: a list reaches, or
    excludes, what one of its values does.
    """

    #: The entity's own registry row, and its device's.
    ROWS = {
        "no area and no device": ({}, {}),
        "an area": ({"area_id": AREA}, {}),
        "a diagnostic entity with an area": (
            {"area_id": AREA, "entity_category": "diagnostic"}, {}),
        "the area of its device": ({"device_id": DEVICE}, {"area_id": AREA}),
        "a labeled device below another": (
            {"device_id": DEVICE, "labels": [OTHER_LABEL]},
            {"parent_device_id": PARENT, "labels": [AREA_LABEL]}),
        "a disabled entity of a device": (
            {"device_id": DEVICE, "area_id": OTHER_AREA, "disabled_by": "user"}, {}),
        "a hidden entity of a device": (
            {"device_id": DEVICE, "area_id": AREA, "hidden_by": "user",
             "labels": [LABEL]}, {}),
    }
    #: The fields after the change. ``None`` for the hidden state shows it.
    CHANGES = (
        {"labels": [LABEL]},
        {"area_id": AREA},
        {"area_id": None},
        {"area_id": OTHER_AREA, "labels": [LABEL]},
        {"labels": [AREA_LABEL], "hidden_by": "user"},
        {"area_id": OTHER_AREA, "hidden_by": None},
    )
    #: What the scan holds when a registry was not read, or has no such row.
    READS = {
        "everything": ((), ()),
        "no entity registry": (("entity",), ("entities",)),
        "no device registry": (("device",), ("devices",)),
        "no area registry": (("area",), ("areas",)),
        "no row of the entity": ((), ("entities",)),
    }

    @staticmethod
    def steps() -> list[TargetStep]:
        literals = (
            (), (("device", DEVICE),), (("area", AREA),), (("floor", FLOOR),), (("label", LABEL),),
            (("label", LABEL), ("area", AREA)), (("label", AREA_LABEL), ("device", DEVICE)),
        )
        templates = ((), *((f"{kind}_templated",) for kind in KINDS), ("target_templated",))
        excludes = (
            ((), ()), ((("entity", TARGET.upper()),), ()), ((("device", DEVICE),), ()),
            ((("area", AREA),), ()), ((("label", LABEL),), ()), ((("label", LABEL.upper()),), ()),
            ((("label", OTHER_LABEL),), ("exclude_templated",)),
        )
        return [
            TargetStep(
                source_type="automation", source_id="synthetic_unlock",
                source_entity_id="automation.synthetic_unlock", config_path="action[0]",
                selections=selections, excludes=exclude, dynamic=(*templated, *unread),
            )
            for selections, templated, (exclude, unread) in product(literals, templates, excludes)
            if selections or templated
        ]

    @staticmethod
    def registry(entry: dict, device: dict):
        return target_membership(
            [entry],
            [{"id": DEVICE, **device}, {"id": PARENT, "area_id": OTHER_AREA}],
            AREAS, [{"floor_id": FLOOR}, {"floor_id": OTHER_FLOOR}], LABELS,
        )

    @staticmethod
    def can_differ(step: TargetStep, sides: list[tuple[frozenset, frozenset]]) -> bool:
        """Whether some value of the templates makes the change decide the call."""

        anything = not set(UNREAD_TARGET).isdisjoint(step.dynamic)
        selected = [(), *(
            (item,) for item in EVERY_ID
            if anything or f"{item[0]}_templated" in step.dynamic
        )]
        excluded = [()]
        if anything or not set(UNREAD_EXCLUDE).isdisjoint(step.dynamic):
            excluded += [(item,) for item in (*EVERY_ID, ("entity", TARGET))]
        literal = {(kind, item.lower() if kind == "entity" else item)
                   for kind, item in step.excludes}
        for more, less in product(selected, excluded):
            before, after = (
                not reached.isdisjoint((*step.selections, *more))
                and left_out.isdisjoint((*literal, *less))
                for reached, left_out in sides
            )
            if before != after:
                return True
        return False

    def test_no_call_that_the_change_can_decide_is_left_out(self):
        steps = self.steps()
        checked, wrong = 0, []
        for (name, (row, device)), change in product(self.ROWS.items(), self.CHANGES):
            current = registry_entry(TARGET, **row)
            final = {**current, **change}
            if all(current[field] == final[field] for field in ("labels", "area_id")):
                continue
            sides = []
            for entry in (current, final):
                full = self.registry(entry, device)
                sides.append((target_keys(full, TARGET),
                              target_keys(full, TARGET, exclude=True) | {("entity", TARGET)}))
            truth = [self.can_differ(step, sides) for step in steps]
            full = self.registry(current, device)
            for reads, (unread, empty) in self.READS.items():
                known = TargetReferences(
                    registries={kind: "failed" if kind in unread else "read"
                                for kind in ("entity", *KINDS)},
                    membership=replace(full, **{field: {} for field in empty}),
                )
                for step, differs in zip(steps, truth):
                    disclosure = build_consumer_disclosure(
                        SimpleNamespace(target_references=replace(known, steps=(step,))),
                        entity_id=TARGET, current=current, final=final,
                        reference_definitions=DEFINITIONS,
                    )
                    proven = disclosure["consumer_count"] > 0
                    possible = GAP in disclosure["coverage_gaps"]
                    readable = reads == "everything" and not step.dynamic
                    checked += 1
                    if (
                        (differs and not (proven or possible))
                        or (proven and possible)
                        or possible != (disclosure.get("possible_consumer_count") == 1)
                        or (readable and (possible or proven != differs))
                    ):
                        wrong.append((name, change, reads, step.selections, step.dynamic,
                                      step.excludes, differs, proven, possible))
        self.assertEqual((len(wrong), wrong[:5]), (0, []), f"of {checked}")
        self.assertGreater(checked, 45_000)


class WholePlanTests(EntityMetadataServiceTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ws.labels = LABELS
        self.ws.areas = AREAS
        self.add_entity(TARGET)

    async def automation(self, *actions: dict) -> None:
        self.snapshot = await scan(home(automation("synthetic_unlock", *actions)))

    async def page(self, created: dict) -> str:
        granted = self.service.approve(created["plan_id"], created["plan_hash"])
        review, csrf = await self.service.issue_external_csrf(
            created["plan_id"], granted["challenge_id"]
        )
        return _render_review("", review, csrf)

    def rating(self, created: dict) -> tuple:
        decision = created["policy_decision"]
        return (
            created["risk"]["level"],
            decision["policy_class"],
            decision["physical_consequence"],
            decision["required_acknowledgements"],
        )

    HIGH = ("high", "elevated_admin", "safety_critical",
            ["plan_approval", "elevated_risk_acknowledgement"])
    LOW = ("low", "standard_admin", "none", ["plan_approval"])

    async def test_the_rating_of_each_target(self):
        light = {"entity_id": "light.synthetic_kitchen"}
        for action, label, area in (
            (call(data={"label_id": OTHER_LABEL}), self.LOW, self.LOW),
            (call(data={"label_id": LABEL}), self.HIGH, self.LOW),
            (call(target={"label_id": AREA_LABEL}), self.LOW, self.HIGH),
            (call(target={"floor_id": FLOOR}), self.LOW, self.HIGH),
            (call(data={"label_id": TEMPLATE}), self.HIGH, self.HIGH),
            (call(data={"area_id": TEMPLATE}), self.LOW, self.HIGH),
            (call(data_template={"floor_id": TEMPLATE}), self.LOW, self.HIGH),
            (call(data=TEMPLATE), self.HIGH, self.HIGH),
            (call(target=TEMPLATE), self.HIGH, self.HIGH),
            (call("light.turn_on", target=light, data={"brightness": TEMPLATE}),
             self.LOW, self.LOW),
            (call(data={"label_id": TEMPLATE}, target={"label_id": OTHER_LABEL}),
             self.LOW, self.LOW),
            (call("light.turn_on", target={"label_id": TEMPLATE}), self.LOW, self.LOW),
        ):
            await self.automation(action)
            for change, expected in (
                ({"add_labels": [LABEL]}, label), ({"area_id": AREA}, area),
            ):
                with self.subTest(action=action, change=change):
                    created = await self.create(entity_id=TARGET, **change)
                    self.assertEqual(self.rating(created), expected)

    async def test_each_family_the_change_decides_as_a_whole_plan(self):
        device, area = {"device_id": DEVICE}, {"area_id": AREA}
        unlabel = {"exclude": {"label_id": LABEL}}
        for name, target, row, change, options in (
            ("a literal exclude, and no row", {**device, "exclude": area}, device,
             {"area_id": AREA}, {"no_row": True}),
            ("hidden, and a failed registry", {"floor_id": FLOOR}, area,
             {"add_labels": [LABEL], "hidden": True}, {"failed": ("area",)}),
            ("a templated device and an exclude", {"device_id": TEMPLATE, **unlabel}, device,
             {"add_labels": [LABEL]}, {}),
            ("a templated area and an exclude", {"area_id": TEMPLATE, **unlabel}, area,
             {"add_labels": [LABEL]}, {}),
        ):
            with self.subTest(name=name):
                self.add_entity(TARGET, **row)
                snapshot = await scan(home(
                    automation("synthetic_unlock", call(target=target)),
                    row=row, failed=options.get("failed", ())))
                self.snapshot = without_row(snapshot) if options.get("no_row") else snapshot
                created = await self.create(entity_id=TARGET, **change)
                self.assertEqual(self.rating(created), self.HIGH)
                disclosure = created["dry_run_results"]["entity_metadata"]["consumer_disclosure"]
                self.assertEqual(disclosure["possible_consumer_count"], 1)
                self.assertEqual(disclosure["consumer_count"], 0)
                self.assertIn(GAP, disclosure["coverage_gaps"])
                self.assertIn("safety_critical", await self.page(created))
                await self.approve(created)
                self.assertEqual((await self.apply(created))["status"], "applied")

    async def test_an_unreadable_target_is_disclosed_and_the_plan_still_applies(self):
        await self.automation(call(target={"label_id": TEMPLATE}))
        created = await self.create(entity_id=TARGET, add_labels=[LABEL])
        disclosure = created["dry_run_results"]["entity_metadata"]["consumer_disclosure"]
        self.assertEqual(disclosure["possible_consumer_count"], 1)
        self.assertIn(GAP, disclosure["coverage_gaps"])
        page = await self.page(created)
        self.assertIn("safety_critical", page)
        self.assertIn("Entity metadata change elevated: e2_indexed_physical_consumer", page)
        await self.approve(created)
        result = await self.apply(created)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.ws.entries[TARGET]["labels"], [LABEL])

    async def test_a_gap_that_appears_after_approval_is_refused_before_dispatch(self):
        self.snapshot = dependency_snapshot()
        created = await self.create(entity_id=TARGET, area_id=AREA)
        self.assertEqual(self.rating(created), self.LOW)
        await self.approve(created)
        await self.automation(call(target={"floor_id": TEMPLATE}))
        result = await self.apply(created)
        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.ws.updates(), [])


if __name__ == "__main__":
    unittest.main()
