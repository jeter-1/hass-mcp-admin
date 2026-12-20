"""HAMCP-619: device, area, floor and label targets are indexed as consumers.

The targets live in a side field of the dependency snapshot, outside
``snapshot_fingerprint``. Membership is resolved per query (E4a F) with the
rules of Core 2026.12.2 ``_async_extract_referenced_entity_ids`` for a service
call. ``change_impact_analysis`` reports the read in a required
``target_kinds`` row; ``configuration_integrity_analysis`` carries a coverage
note and no new finding type (E4b C). Dashboard card actions are not read for
targets (HAMCP-771 in 2.19), so with dashboards requested the row is complete
only after a complete dashboard read of no document (Q-B4-3).

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import inspect
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.dependency import extraction  # noqa: E402
from ha_mcp_engineering.dependency import index as index_module  # noqa: E402
from ha_mcp_engineering.dependency import provider as dependency_provider  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.dependency_reader import NO_SAVED_CONFIGURATION  # noqa: E402
from ha_mcp_engineering.dependency.extraction import (  # noqa: E402
    build_target_references,
    extract_service_references,
    extract_target_steps,
    target_membership,
)
from ha_mcp_engineering.dependency import script_sources  # noqa: E402
from ha_mcp_engineering.dependency import yaml_sources  # noqa: E402
from ha_mcp_engineering.impact import provider as impact_provider  # noqa: E402
from ha_mcp_engineering.integrity import provider as integrity_provider  # noqa: E402
from ha_mcp_engineering.dependency import service as dependency_service  # noqa: E402
from ha_mcp_engineering.dependency.index import (  # noqa: E402
    DependencyIndex,
    target_dashboard_documents,
    target_keys,
    target_membership_findings,
    target_query_entities,
    target_reader_ids,
    target_reference_summary,
    target_step_visible,
    target_summary_warnings,
)
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.dependency.models import (  # noqa: E402
    DependencyFinding,
    TargetAreaMember,
    TargetDeviceMember,
    TargetEntityMember,
    TargetMembership,
    TargetStep,
    snapshot_fingerprint,
)
from ha_mcp_engineering.impact.provider import (  # noqa: E402
    DirectHaImpactProvider,
    target_diagnostic_identity,
    target_kinds_coverage,
)
from tests.hamcp209_fixtures import SYNTHETIC_DEVICE_ID, read_blueprint, record  # noqa: E402
from tests import test_change_impact_analysis as impact_base  # noqa: E402
from tests.test_hamcp227_global_sources import (  # noqa: E402
    BLUEPRINT_READER,
    DEFAULT_DASHBOARD,
    FakeReader,
    Home,
    build,
    registry_row,
)
from tests.test_hamcp482_integrity_scripts_templates import Harness, rows  # noqa: E402
from tests.hamcp212_fixtures import SyntheticScriptHome, script  # noqa: E402
from tests.test_hamcp212_loaded_script_config import provider_for  # noqa: E402
from tests.test_hamcp209_fast_dependency_index import (  # noqa: E402
    _single_automation,
    provider_for as provider_209,
)
from tests import test_dependency_build_authority as authority_base  # noqa: E402
from tests import test_hamcp264_yaml_dependency_sources as yaml_base  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.profiles import CORE_CAPABILITY_PROFILES  # noqa: E402


LIGHT = "light.synthetic_target_619"
ALL_READ = {"entity": "read", "device": "read", "area": "read", "floor": "read", "label": "read"}


def entity(*, device_id=None, area_id=None, labels=(), hidden=False, primary=True, disabled=False):
    return TargetEntityMember(device_id, area_id, tuple(labels), hidden, primary, disabled)


def world(*, member=None, devices=None, areas=None, floors=(), labels=()):
    return TargetMembership(
        entities={LIGHT: member or entity()},
        devices=devices or {},
        areas=areas or {},
        floors=frozenset(floors),
        labels=frozenset(labels),
    )


def step(*selections, excludes=(), dynamic=(), source_type="automation", origin="automation",
         source_id="synthetic_a619", path="$.action[0]"):
    return TargetStep(
        source_type=source_type, source_id=source_id,
        source_entity_id=f"automation.{source_id}" if source_type == "automation" else None,
        config_path=path, selections=tuple(selections), excludes=tuple(excludes),
        dynamic=tuple(dynamic), origin=origin, source_name=None,
    )


def references(*steps, membership=None, registries=None, gaps=None, documents=None):
    return build_target_references(
        steps, documents=documents or {"automation": 1}, gaps=gaps or {},
        registries=dict(ALL_READ if registries is None else registries),
        membership=membership or world(areas={"synthetic_area": TargetAreaMember(None, ())}),
    )


def extract(*actions, source_type="automation", origin="automation"):
    root = "sequence" if source_type == "script" else "action"
    return extract_target_steps(
        {root: list(actions)}, source_type=source_type, source_id="synthetic_x619",
        source_entity_id=None, origin=origin,
    )


class GlobalSources:
    """The two members the target summary reads from ``GlobalSourceDiagnostics``."""

    def __init__(self, dashboard="complete", documents=0, yaml="complete"):
        self.rows = {"dashboard": dashboard, "template": yaml, "script": yaml}
        self.profile = {"dashboard": {"successful_documents": documents}} if documents != "absent" else {}

    def coverage_for(self, source_type):
        completeness = self.rows.get(source_type)
        return None if completeness is None else SimpleNamespace(completeness=completeness)


class ExtractionTests(unittest.TestCase):
    """The step parse follows Core's target build order and never renders a template."""

    def test_data_then_data_template_then_target_later_keys_win(self):
        steps, _ = extract({"action": "light.turn_on", "data": {"area_id": "data_area"},
                            "data_template": {"area_id": "template_area", "floor_id": "f1"},
                            "target": {"area_id": "target_area"}})
        self.assertEqual(steps[0].selections, (("area", "target_area"), ("floor", "f1")))

    def test_every_kind_in_lists_and_strings_and_the_legacy_service_key(self):
        steps, _ = extract({"service": "light.turn_on", "target": {
            "device_id": ["d1", "d2"], "area_id": "a1", "floor_id": ["f1"], "label_id": "l1"}})
        self.assertEqual(steps[0].selections, (
            ("device", "d1"), ("device", "d2"), ("area", "a1"), ("floor", "f1"), ("label", "l1")))
        self.assertEqual(steps[0].config_path, "$.action[0]")

    def test_an_entity_only_call_or_a_non_call_is_not_a_step(self):
        steps, gaps = extract(
            {"action": "light.turn_on", "target": {"entity_id": LIGHT}},
            {"action": "light.turn_on", "entity_id": LIGHT},
            {"delay": 5, "target": {"area_id": "a1"}},
            {"action": "light.turn_on", "target": {"area_id": "none"}},
        )
        self.assertEqual((steps, gaps), ([], {}))

    def test_a_repeated_id_is_one_selection(self):
        steps, _ = extract({"action": "light.turn_on", "data": {"area_id": "a1"},
                            "target": {"area_id": ["a1", "a1"], "exclude": {"label_id": ["l", "l"]}}})
        self.assertEqual((steps[0].selections, steps[0].excludes), ((("area", "a1"),), (("label", "l"),)))

    def test_none_in_a_list_is_a_literal_id_as_in_core(self):
        # Core 2026.12.2 _has_match: only the whole value "none" matches nothing.
        steps, gaps = extract({"action": "light.turn_on", "target": {
            "area_id": ["none", "a1"], "exclude": {"label_id": ["none"]}}})
        self.assertEqual(gaps, {})
        self.assertEqual(steps[0].selections, (("area", "none"), ("area", "a1")))
        self.assertEqual(steps[0].excludes, (("label", "none"),))

    def test_templated_and_malformed_targets_are_named_never_rendered(self):
        cases = [
            ({"target": "{{ area_entities('a1') }}"}, ("target_templated",)),
            ({"data": "{{ {'area_id': 'a1'} }}"}, ("data_templated",)),
            ({"target": {"area_id": "{{ 'a1' }}"}}, ("area_templated",)),
            ({"target": {"label_id": 7}}, ("malformed",)),
            ({"target": ["a1"]}, ("malformed",)),
            ({"target": {"device_id": ""}}, ("malformed",)),
            ({"target": {"area_id": ["", 7]}}, ("malformed",)),
        ]
        for extra, dynamic in cases:
            with self.subTest(extra=extra):
                steps, _ = extract({"action": "light.turn_on", **extra})
                self.assertEqual([(item.selections, item.dynamic) for item in steps], [((), dynamic)])

    def test_exclude_is_parsed_and_alone_never_makes_a_step(self):
        steps, _ = extract({"action": "light.turn_on", "target": {
            "area_id": "a1", "exclude": {"entity_id": "Light.Synthetic_X", "device_id": "d9"}}})
        self.assertEqual(steps[0].excludes, (("entity", "Light.Synthetic_X"), ("device", "d9")))
        templated, _ = extract({"action": "light.turn_on", "target": {
            "area_id": "a1", "exclude": {"label_id": "{{ 'l' }}"}}})
        self.assertEqual(templated[0].dynamic, ("exclude_templated",))
        malformed, _ = extract({"action": "light.turn_on", "target": {"area_id": "a1", "exclude": 3}})
        self.assertEqual(malformed[0].dynamic, ("exclude_malformed",))
        # A malformed id in an exclude block outranks a templated one.
        for block in ({"area_id": 5}, {"area_id": 5, "label_id": "{{ 'l' }}"}):
            with self.subTest(block=block):
                bad, _ = extract({"action": "light.turn_on", "target": {"area_id": "a1", "exclude": block}})
                self.assertEqual(bad[0].dynamic, ("exclude_malformed",))
        string, _ = extract({"action": "light.turn_on", "target": {"area_id": "a1", "exclude": "{{ 'x' }}"}})
        self.assertEqual(string[0].dynamic, ("exclude_templated",))
        alone, _ = extract({"action": "light.turn_on", "target": {
            "entity_id": LIGHT, "exclude": "{{ 'x' }}"}})
        self.assertEqual(alone, [])

    def test_nested_steps_are_reached_and_disabled_steps_skipped(self):
        steps, gaps = extract({"choose": [{"sequence": [
            {"action": "light.turn_on", "target": {"area_id": "a1"}},
            {"action": "light.turn_on", "enabled": False, "target": {"area_id": "a2"}},
        ]}]}, {"if": [], "then": [{"action": "light.turn_on", "enabled": "{{ x }}",
                                   "target": {"area_id": "a3"}}]})
        self.assertEqual([(item.config_path, item.selections) for item in steps],
                         [("$.action[0].choose[0].sequence[0]", (("area", "a1"),))])
        self.assertEqual(gaps, {"target_reference_enabled_unresolved": 1})

    def test_the_walk_gaps_equal_the_service_walk_gaps(self):
        configs = [
            ("script", {"sequence": [5, {"action": "x.y", "enabled": "maybe"},
                                     {"choose": "bad"}, {"repeat": 3}]}),
            ("automation", {"action": [], "actions": []}),
        ]
        for source_type, config in configs:
            with self.subTest(source_type=source_type):
                _, service = extract_service_references(
                    config, source_type=source_type, source_id="s", source_entity_id=None)
                _, target = extract_target_steps(
                    config, source_type=source_type, source_id="s", source_entity_id=None)
                self.assertTrue(target)
                self.assertEqual(
                    {code.replace("service_reference", "target_reference"): count
                     for code, count in service.items()},
                    target,
                )

    def test_the_id_and_step_caps_are_named_gaps(self):
        ids = [f"d{index}" for index in range(extraction.MAX_TARGET_IDS_PER_STEP + 1)]
        steps, gaps = extract({"action": "light.turn_on", "target": {"device_id": ids}})
        self.assertEqual(len(steps[0].selections), extraction.MAX_TARGET_IDS_PER_STEP)
        self.assertIn("malformed", steps[0].dynamic)
        self.assertEqual(gaps, {"target_reference_ids_exceeded": 1})
        # A top-level entity id list is read for its id cap only, never as a dynamic target.
        entities = [f"light.synthetic_{index}" for index in range(extraction.MAX_TARGET_IDS_PER_STEP + 1)]
        steps, gaps = extract({"action": "light.turn_on", "entity_id": entities, "target": {"area_id": "a1"}})
        self.assertEqual((steps[0].dynamic, gaps), ((), {"target_reference_ids_exceeded": 1}))
        call = {"action": "light.turn_on", "target": {"area_id": "a1"}}
        with patch.object(extraction, "MAX_TARGET_STEPS", 2):
            steps, gaps = extract(call, call, call)
        self.assertEqual((len(steps), gaps), (2, {"target_reference_limit_exceeded": 1}))

    def test_yaml_origin_and_script_root(self):
        steps, _ = extract({"action": "light.turn_on", "target": {"label_id": "l1"}},
                           source_type="script", origin="yaml")
        self.assertEqual((steps[0].origin, steps[0].config_path), ("yaml", "$.sequence[0]"))


class MembershipRowTests(unittest.TestCase):
    def test_registry_rows_map_to_the_fields_core_reads(self):
        membership = target_membership(
            [{"entity_id": "Light.Synthetic_Row", "device_id": "d1", "area_id": "", "labels": ["b", "a", 3],
              "hidden_by": "user", "entity_category": "config", "disabled_by": None},
             {"entity_id": 5}, "bad"],
            [{"id": "d1", "area_id": "a1", "parent_device_id": "d0", "labels": ["l"]}, {"id": ""}],
            [{"area_id": "a1", "floor_id": "f1", "labels": []}],
            None,
            [{"label_id": "l"}],
        )
        self.assertEqual(membership.entities, {"light.synthetic_row": entity(
            device_id="d1", labels=("a", "b"), hidden=True, primary=False)})
        self.assertEqual(membership.devices, {"d1": TargetDeviceMember("a1", "d0", ("l",))})
        self.assertEqual(membership.areas, {"a1": TargetAreaMember("f1", ())})
        self.assertEqual((membership.floors, membership.labels), (frozenset(), frozenset({"l"})))
        disabled = target_membership([{"entity_id": LIGHT, "disabled_by": "user"}], None, None, None, None)
        self.assertEqual(disabled.entities[LIGHT], entity(disabled=True))


class CoreMembershipRuleTests(unittest.TestCase):
    """Each rule of Core 2026.12.2 target resolution, inverted per entity."""

    def keys(self, member, **kwargs):
        exclude = kwargs.pop("exclude", False)
        return target_keys(world(member=member, **kwargs), LIGHT, exclude=exclude)

    def test_a_label_reaches_any_entity_that_is_not_hidden(self):
        for flags in ({}, {"primary": False}, {"disabled": True}):
            with self.subTest(flags=flags):
                self.assertIn(("label", "l1"), self.keys(entity(labels=["l1"], **flags)))
        self.assertNotIn(("label", "l1"), self.keys(entity(labels=["l1"], hidden=True)))

    def test_a_device_reaches_enabled_visible_primary_entities(self):
        devices = {"d1": TargetDeviceMember(None, None, ("dl",))}
        self.assertTrue({("device", "d1"), ("label", "dl")} <= self.keys(
            entity(device_id="d1"), devices=devices))
        for flags in ({"disabled": True}, {"hidden": True}, {"primary": False}):
            with self.subTest(flags=flags):
                self.assertEqual(frozenset(), self.keys(entity(device_id="d1", **flags), devices=devices))

    def test_a_parent_device_reaches_its_childs_entities(self):
        devices = {"child": TargetDeviceMember(None, "parent", ()),
                   "parent": TargetDeviceMember("parent_area", None, ("pl",))}
        keys = self.keys(entity(device_id="child"), devices=devices)
        self.assertTrue({("device", "child"), ("device", "parent"), ("label", "pl"),
                         ("area", "parent_area")} <= keys)

    def test_a_grandparent_area_is_not_inherited(self):
        devices = {"child": TargetDeviceMember(None, "parent", ()),
                   "parent": TargetDeviceMember("parent_area", "grand", ())}
        self.assertNotIn(("area", "parent_area"), self.keys(entity(device_id="child"), devices=devices))

    def test_an_own_area_its_floor_and_its_labels(self):
        areas = {"a1": TargetAreaMember("f1", ("al",))}
        self.assertEqual(self.keys(entity(area_id="a1"), areas=areas),
                         {("area", "a1"), ("floor", "f1"), ("label", "al")})
        self.assertEqual(frozenset(), self.keys(entity(area_id="a1", hidden=True), areas=areas))
        self.assertEqual(frozenset(), self.keys(entity(area_id="a1", primary=False), areas=areas))
        # A disabled entity with its own area is still reached by the area.
        self.assertIn(("area", "a1"), self.keys(entity(area_id="a1", disabled=True), areas=areas))

    def test_the_own_area_overrides_the_device_area(self):
        devices = {"d1": TargetDeviceMember("device_area", None, ())}
        keys = self.keys(entity(device_id="d1", area_id="own_area"), devices=devices)
        self.assertIn(("area", "own_area"), keys)
        self.assertNotIn(("area", "device_area"), keys)

    def test_the_device_area_reaches_only_enabled_entities(self):
        devices = {"d1": TargetDeviceMember("device_area", None, ())}
        self.assertIn(("area", "device_area"), self.keys(entity(device_id="d1"), devices=devices))
        self.assertNotIn(("area", "device_area"),
                         self.keys(entity(device_id="d1", disabled=True), devices=devices))

    def test_exclude_mode_keeps_hidden_and_category_entities(self):
        devices = {"d1": TargetDeviceMember("a1", None, ())}
        member = entity(device_id="d1", labels=["l1"], hidden=True, primary=False)
        self.assertEqual(frozenset(), self.keys(member, devices=devices))
        self.assertTrue({("device", "d1"), ("area", "a1"), ("label", "l1")}
                        <= self.keys(member, devices=devices, exclude=True))

    def test_an_entity_missing_from_the_registry_is_reached_by_none(self):
        self.assertEqual(frozenset(), target_keys(world(), "light.synthetic_absent"))


class FindingTests(unittest.TestCase):
    def setUp(self):
        self.membership = world(member=entity(device_id="d1", area_id="a1"),
                                devices={"d1": TargetDeviceMember(None, None, ())},
                                areas={"a1": TargetAreaMember("f1", ())})

    def findings(self, *steps, step_visible=None, entity_ids=(LIGHT,)):
        return target_membership_findings(
            references(*steps, membership=self.membership), entity_ids, step_visible=step_visible)

    def test_each_matched_selection_is_one_query_time_finding(self):
        found = self.findings(step(("area", "a1"), ("floor", "f1"), ("label", "other")))
        self.assertEqual([item.relation for item in found], ["target_area_member", "target_floor_member"])
        self.assertTrue(all(item.evidence_id.startswith("tgt_") and len(item.evidence_id) == 28
                            for item in found))
        self.assertEqual({item.match_type for item in found}, {"target_membership"})
        self.assertEqual(len({item.evidence_id for item in found}), 2)

    def test_an_exclude_by_entity_any_case_or_by_kind_removes_the_step(self):
        for excludes in ([("entity", "LIGHT.Synthetic_Target_619")], [("device", "d1")], [("floor", "f1")]):
            with self.subTest(excludes=excludes):
                self.assertEqual([], self.findings(step(("area", "a1"), excludes=excludes)))
        kept = self.findings(step(("area", "a1"), excludes=[("device", "other")]))
        self.assertEqual(len(kept), 1)

    def test_an_exclude_reaches_a_category_entity_that_the_device_selection_does_not(self):
        # Core resolves an exclude block keeping category and hidden entities.
        self.membership = world(member=entity(device_id="d1", labels=["l1"], primary=False),
                                devices={"d1": TargetDeviceMember(None, None, ())})
        self.assertEqual([], self.findings(step(("label", "l1"), excludes=[("device", "d1")])))
        self.assertEqual(len(self.findings(step(("label", "l1"), excludes=[("device", "other")]))), 1)

    def test_a_withheld_step_and_an_empty_side_field_give_nothing(self):
        self.assertEqual([], self.findings(step(("area", "a1")), step_visible=lambda item: False))
        self.assertEqual([], target_membership_findings(None, [LIGHT]))
        self.assertEqual([], self.findings(step(("area", "a1")), entity_ids=("light.synthetic_absent",)))


class QueryEntityTests(unittest.TestCase):
    @staticmethod
    def group(target, source):
        return DependencyFinding(
            evidence_id=f"e_{source}", target_entity_id=target, source_type="group",
            source_id=source, source_entity_id=source, source_name=None, relation="member",
            config_path="$", match_type="exact", evidence_summary="synthetic")

    def test_intermediates_follow_depth_and_the_bound(self):
        chain = [self.group(LIGHT, "group.a"), self.group("group.a", "group.b")]
        self.assertEqual(target_query_entities(chain, LIGHT, include_indirect=False, max_depth=2), (LIGHT,))
        self.assertEqual(target_query_entities(chain, LIGHT, include_indirect=True, max_depth=1),
                         (LIGHT, "group.a"))
        self.assertEqual(target_query_entities(chain, LIGHT, include_indirect=True, max_depth=2),
                         (LIGHT, "group.a", "group.b"))
        template = replace(self.group(LIGHT, "sensor.synthetic_t"), source_type="template")
        automation = replace(self.group(LIGHT, "automation.synthetic_a"), source_type="automation")
        self.assertEqual(target_query_entities([template, automation], LIGHT, include_indirect=True, max_depth=2),
                         (LIGHT, "sensor.synthetic_t"))
        wide = [self.group(LIGHT, f"group.g{index}") for index in range(5)]
        with patch.object(index_module, "MAX_TARGET_QUERY_ENTITIES", 3):
            self.assertEqual(
                len(target_query_entities(wide, LIGHT, include_indirect=True, max_depth=2)), 3)


class SummaryTests(unittest.TestCase):
    def summary(self, *steps, requested=("automation",), **kwargs):
        options = {key: kwargs.pop(key) for key in ("withheld", "reader", "reader_scripts", "dashboard_documents")
                   if key in kwargs}
        return target_reference_summary(references(*steps, **kwargs), set(requested), **options)

    def test_a_fully_read_target_set_has_no_reason(self):
        result = self.summary(step(("area", "synthetic_area")))
        self.assertEqual((result["steps"], result["reasons"]), (1, []))

    def test_each_reason(self):
        cases = [
            ({"registries": {**ALL_READ, "area": "failed"}}, "target_registry_not_read"),
            ({"gaps": {"target_reference_nodes_exceeded": 1}}, "target_walk_gap"),
            ({"withheld": frozenset({"template"}), "requested": ("automation", "template"),
              "documents": {"yaml_template": 1}}, "yaml_targets_withheld"),
            ({"reader_scripts": 2, "requested": ("automation", "script")}, "script_targets_not_read"),
        ]
        for kwargs, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(self.summary(step(("area", "synthetic_area")), **kwargs)["reasons"], [reason])
        self.assertEqual(self.summary(step(dynamic=["target_templated"]))["reasons"], ["dynamic_target"])
        self.assertEqual(self.summary(step(("device", "synthetic_absent")))["reasons"],
                         ["unknown_device_target"])

    def test_a_reason_needs_its_condition(self):
        cases = [
            {"withheld": frozenset({"template"}), "requested": ("automation", "template"),
             "documents": {"yaml_template": 0}},
            {"reader_scripts": 2, "requested": ("automation",)},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.summary(step(("area", "synthetic_area")), **kwargs)["reasons"], [])

    def test_unknown_ids_are_listed_only_for_a_read_registry(self):
        result = self.summary(step(("area", "synthetic_absent")), registries={**ALL_READ, "area": "failed"})
        self.assertNotIn("area", result["unknown"])
        self.assertNotIn("area", result["unknown_ids"])

    def test_an_unlisted_device_id_is_not_called_missing_in_core(self):
        # R1-M1: the list has the split device; the call names the pre-migration
        # composite id, which Core still resolves.  Partial, and not called missing.
        result = self.summary(step(("device", "synthetic_composite_619")))
        self.assertEqual(result["reasons"], ["unknown_device_target"])
        warnings = " ".join(target_summary_warnings(result))
        self.assertNotIn("treats it as missing", warnings)
        self.assertIn("pre-migration composite id that Core still resolves", warnings)
        self.assertIn("This read cannot tell them apart.", warnings)
        snapshot = SimpleNamespace(target_references=references(step(("device", "synthetic_composite_619"))),
                                   script_diagnostics=None)
        self.assertEqual(target_kinds_coverage(snapshot, {"automation"}, GlobalSources()).completeness, "partial")

    def test_the_warnings_are_capped_at_ten(self):
        summary = self.summary(
            step(("device", "x"), ("area", "x"), ("floor", "x"), ("label", "x"), dynamic=["malformed"]),
            registries={**ALL_READ, "entity": "failed"}, gaps={"target_reference_nodes_exceeded": 1},
            documents={"automation": 1, "yaml_template": 1}, withheld=frozenset({"template"}),
            reader_scripts=1, dashboard_documents=None,
            requested=("automation", "template", "script", "dashboard"))
        self.assertEqual((len(summary["reasons"]), len(summary["unknown_ids"])), (7, 4))
        self.assertEqual(len(target_summary_warnings(summary)), 10)

    def test_an_unread_entity_registry_is_named_first(self):
        result = self.summary(step(("area", "synthetic_area")),
                              registries={**ALL_READ, "entity": "failed", "label": "failed"})
        self.assertEqual(result["unread_registries"], ["entity"])
        result = self.summary(step(("label", "l1")), registries={**ALL_READ, "entity": "failed", "label": "failed"})
        self.assertEqual(result["unread_registries"], ["entity", "label"])

    def test_an_unknown_area_is_listed_but_is_not_a_reason(self):
        steps = [step(("area", f"synthetic_unknown_{index:02d}"), path=f"$.action[{index}]")
                 for index in range(25)]
        result = self.summary(*steps, step(("area", "not plain!"), path="$.action[99]"))
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["unknown"]["area"], 26)
        self.assertEqual(len(result["unknown_ids"]["area"]), index_module.MAX_TARGET_UNKNOWN_IDS)
        self.assertNotIn("not plain!", result["unknown_ids"]["area"])

    def test_unrequested_and_withheld_steps_do_not_count(self):
        result = self.summary(step(("area", "synthetic_area")),
                              step(("area", "x"), source_type="scene"),
                              step(("area", "y"), source_type="template", origin="yaml"),
                              requested=("automation", "template"), withheld=frozenset({"template"}))
        self.assertEqual(result["steps"], 1)


    def test_the_current_reader_steps_count_and_a_shadowed_yaml_script_does_not(self):
        reader_step = step(("area", "a1"), source_type="script", origin="script_reader", source_id="s1")
        yaml_step = step(("area", "a1"), source_type="script", origin="yaml", source_id="s1")
        other_yaml = step(("area", "a1"), source_type="script", origin="yaml", source_id="s2")
        current = self.summary(reader_step, yaml_step, other_yaml, requested=("script",),
                               registries=ALL_READ, reader=frozenset({"s1"}))
        self.assertEqual((current["steps"], current["reasons"]), (2, []))
        withdrawn = self.summary(reader_step, yaml_step, other_yaml, requested=("script",),
                                 registries=ALL_READ, reader_scripts=1)
        self.assertEqual((withdrawn["steps"], withdrawn["reasons"]), (2, ["script_targets_not_read"]))


class DashboardActionTests(unittest.TestCase):
    """Q-B4-3: dashboard card actions are not read for targets (HAMCP-771 in 2.19)."""

    def reasons(self, documents, requested=("automation", "dashboard")):
        return target_reference_summary(
            references(step(("area", "synthetic_area"))), set(requested),
            dashboard_documents=documents)["reasons"]

    def test_complete_only_on_a_complete_read_of_no_document(self):
        self.assertEqual(self.reasons(0), [])

    def test_partial_when_a_document_was_read_or_the_read_is_incomplete(self):
        for documents in (1, 7, None):
            with self.subTest(documents=documents):
                self.assertEqual(self.reasons(documents), ["dashboard_action_targets_not_read"])

    def test_no_reason_when_dashboards_are_not_requested(self):
        self.assertEqual(self.reasons(None, requested=("automation",)), [])
        self.assertEqual(self.reasons(4, requested=("automation",)), [])

    def test_the_dashboard_document_count(self):
        cases = [
            (None, None),
            (GlobalSources(dashboard=None), None),
            (GlobalSources(dashboard="partial", documents=0), None),
            (GlobalSources(dashboard="unavailable", documents=0), None),
            (GlobalSources(documents=0), 0),
            (GlobalSources(documents=3), 3),
            (GlobalSources(documents=True), None),
            (GlobalSources(documents=-1), None),
            (GlobalSources(documents="absent"), None),
        ]
        for global_sources, expected in cases:
            with self.subTest(case=None if global_sources is None else (global_sources.rows, global_sources.profile)):
                self.assertEqual(target_dashboard_documents(global_sources), expected)

    def test_the_warning_names_the_reason_and_the_count(self):
        def text(documents):
            summary = target_reference_summary(
                references(step(("area", "synthetic_area"))), {"automation", "dashboard"},
                dashboard_documents=documents)
            return " ".join(target_summary_warnings(summary))

        self.assertIn("Dashboard card actions are not read for targets (2 dashboards read)", text(2))
        self.assertIn("(dashboard read not complete)", text(None))
        self.assertNotIn("Dashboard card actions", text(0))

    def test_the_impact_row_complete_and_partial(self):
        snapshot = SimpleNamespace(target_references=references(step(("area", "synthetic_area"))),
                                   script_diagnostics=None)
        requested = {"automation", "dashboard"}
        complete = target_kinds_coverage(snapshot, requested, GlobalSources(documents=0))
        self.assertEqual((complete.completeness, complete.items_examined), ("complete", 1))
        self.assertTrue(complete.assessment_complete)
        for global_sources in (GlobalSources(documents=1), GlobalSources(dashboard="partial"), None):
            with self.subTest(global_sources=global_sources):
                partial = target_kinds_coverage(snapshot, requested, global_sources)
                self.assertEqual(partial.completeness, "partial")
                self.assertFalse(partial.assessment_complete)
                self.assertIn("Dashboard card actions", " ".join(partial.warnings))


class WithheldYamlRowTests(unittest.TestCase):
    def test_the_impact_row_is_partial_while_a_requested_yaml_read_is_withheld(self):
        snapshot = SimpleNamespace(target_references=references(
            step(("area", "synthetic_area")), documents={"automation": 1, "yaml_template": 1}),
            script_diagnostics=None)
        requested = {"automation", "template"}
        self.assertEqual(target_kinds_coverage(snapshot, requested, GlobalSources()).completeness, "complete")
        withheld = target_kinds_coverage(snapshot, requested, GlobalSources(yaml="unavailable"))
        self.assertEqual(withheld.completeness, "partial")
        self.assertIn("template", " ".join(withheld.warnings))

    def test_the_integrity_note_is_partial_while_a_requested_yaml_read_is_withheld(self):
        snapshot = SimpleNamespace(target_references=references(
            step(("area", "synthetic_area")), documents={"automation": 1, "yaml_template": 1}),
            script_diagnostics=None)
        requested = {"automation", "template"}
        note = integrity_provider._target_reference_note
        self.assertEqual(note(snapshot, requested, GlobalSources()).completeness, "complete")
        self.assertEqual(note(snapshot, requested, GlobalSources(yaml="unavailable")).completeness, "partial")

    def test_the_impact_row_names_the_reader_scripts_it_does_not_use(self):
        view = SimpleNamespace(coverage=SimpleNamespace(completeness="complete"),
                               source_providers=(("s1", "p"),))
        snapshot = SimpleNamespace(target_references=references(step(("area", "synthetic_area"))),
                                   script_diagnostics=SimpleNamespace(visible=lambda: view))
        row = target_kinds_coverage(snapshot, {"automation", "script"}, GlobalSources())
        self.assertEqual(row.completeness, "partial")
        self.assertIn("Targets in the 1 scripts the script reader supplies", " ".join(row.warnings))
        self.assertEqual(target_kinds_coverage(snapshot, {"automation"}, GlobalSources()).completeness,
                         "complete")


class FingerprintTests(unittest.TestCase):
    def test_the_side_fingerprint_moves_with_steps_statuses_and_membership(self):
        base = references(step(("area", "synthetic_area")))
        moved = [
            references(step(("area", "other"))),
            references(step(("area", "synthetic_area")), registries={**ALL_READ, "floor": "failed"}),
            references(step(("area", "synthetic_area")), membership=world(member=entity(hidden=True))),
            references(step(("area", "synthetic_area")), membership=world(
                areas={"synthetic_area": TargetAreaMember(None, ())}, labels=["l1"])),
            references(step(("area", "synthetic_area")), membership=world(
                areas={"synthetic_area": TargetAreaMember(None, ())}, floors=["f1"])),
        ]
        self.assertEqual(base.fingerprint, references(step(("area", "synthetic_area"))).fingerprint)
        for item in moved:
            self.assertNotEqual(base.fingerprint, item.fingerprint)
        self.assertEqual(base.by_key, {("area", "synthetic_area"): (0,)})

    def test_the_diagnostic_identity_moves_only_when_a_step_exists(self):
        self.assertEqual(target_diagnostic_identity("g", SimpleNamespace()), "g")
        self.assertEqual(target_diagnostic_identity("g", SimpleNamespace(target_references=references())), "g")
        first = target_diagnostic_identity("g", SimpleNamespace(
            target_references=references(step(("area", "synthetic_area")))))
        second = target_diagnostic_identity("g", SimpleNamespace(
            target_references=references(step(("area", "other")))))
        self.assertNotIn("g", (first, second))
        self.assertNotEqual(first, second)


class _Socket:
    def __init__(self, values):
        self.values = values
        self.sent = []

    async def command(self, payload):
        self.sent.append(payload["type"])
        value = self.values.get(payload["type"], [])
        if isinstance(value, BaseException):
            raise value
        return value


class CollectTests(unittest.IsolatedAsyncioTestCase):
    """The build-time read: lazy, bounded, off the event loop."""

    async def collect(self, steps, values=None, *, yaml_sources=None, entity_complete=True, scripts=None):
        names = []

        async def request(name, call):
            names.append(name)
            return await call()

        socket = _Socket(values or {})
        result = await dependency_provider._collect_target_references(
            request, socket, steps=list(steps), gaps={}, documents={"automation": 1},
            yaml_sources=yaml_sources,
            entity_rows=[{"entity_id": LIGHT, "area_id": "a1"}],
            entity_registry_complete=entity_complete,
            script_diagnostics=scripts,
        )
        return result, names, socket.sent

    async def test_no_selection_reads_no_registry(self):
        result, names, sent = await self.collect([step(dynamic=["target_templated"])])
        self.assertEqual((names, sent), ([], []))
        self.assertEqual(result.registries, {"entity": "read", "device": "not_read", "area": "not_read",
                                             "floor": "not_read", "label": "not_read"})

    async def test_each_registry_is_read_once_through_the_request_bound(self):
        result, names, sent = await self.collect([step(("area", "a1")), step(("label", "l1"))], {
            "config/area_registry/list": [{"area_id": "a1"}]})
        self.assertEqual(sorted(names), ["target_area_registry", "target_device_registry",
                                         "target_floor_registry", "target_label_registry"])
        self.assertEqual(sorted(sent), sorted(dependency_provider._TARGET_REGISTRY_COMMANDS.values()))
        self.assertTrue(all(item.endswith("/list") for item in sent))
        self.assertEqual(set(result.registries.values()), {"read"})
        self.assertIn("a1", result.membership.areas)

    async def test_failed_invalid_and_oversized_reads_contribute_no_rows(self):
        with patch.object(dependency_provider, "MAX_TARGET_REGISTRY_ROWS", 1):
            result, _, _ = await self.collect([step(("area", "a1"))], {
                "config/device_registry/list": RuntimeError("synthetic"),
                "config/area_registry/list": [{"area_id": "a1"}, {"area_id": "a2"}],
                "config/floor_registry/list": {"not": "a list"},
            })
        self.assertEqual(result.registries, {"entity": "read", "device": "failed", "area": "oversized",
                                             "floor": "invalid", "label": "read"})
        self.assertEqual(result.membership.areas, {})

    async def test_a_cancelled_read_is_not_swallowed(self):
        with self.assertRaises(asyncio.CancelledError):
            await self.collect([step(("area", "a1"))], {
                "config/area_registry/list": asyncio.CancelledError()})

    async def test_an_incomplete_entity_registry_gives_no_membership(self):
        result, _, _ = await self.collect([step(("area", "a1"))], entity_complete=False)
        self.assertEqual(result.registries["entity"], "failed")
        self.assertEqual(result.membership.entities, {})

    async def test_the_step_cap_counts_every_dropped_step(self):
        yaml = SimpleNamespace(
            template_coverage=SimpleNamespace(completeness="complete"),
            script_coverage=SimpleNamespace(completeness="unavailable"),
            target_steps=(step(("area", "a1"), source_type="template", origin="yaml", path="$.t"),
                          step(("area", "a1"), source_type="script", origin="yaml", path="$.s")),
            target_gaps={"target_reference_depth_exceeded": 1},
            service_references=SimpleNamespace(documents={"template": 4}),
            script_ids=("one", "two"),
        )
        steps = [step(("area", "a1"), path=f"$.action[{index}]") for index in range(3)]
        with patch.object(dependency_provider, "MAX_TARGET_STEPS", 2):
            result, _, _ = await self.collect(steps, yaml_sources=yaml)
        self.assertEqual(len(result.steps), 2)
        # One automation step and the template step are dropped; the script
        # step is never added, because the YAML script read failed.
        self.assertEqual(result.gaps, {"target_reference_depth_exceeded": 1,
                                       "target_reference_limit_exceeded": 2})
        self.assertEqual(result.documents, {"automation": 1, "yaml_template": 4, "yaml_script": 0})

    async def test_a_failed_yaml_template_read_counts_no_document(self):
        yaml = SimpleNamespace(
            template_coverage=SimpleNamespace(completeness="unavailable"),
            script_coverage=SimpleNamespace(completeness="complete"),
            target_steps=(step(("area", "a1"), source_type="template", origin="yaml", path="$.t"),),
            target_gaps={}, service_references=SimpleNamespace(documents={"template": 4}),
            script_ids=("one",),
        )
        result, _, _ = await self.collect([step(("area", "a1"))], yaml_sources=yaml)
        self.assertEqual(result.documents, {"automation": 1, "yaml_template": 0, "yaml_script": 1})
        self.assertEqual([item.source_type for item in result.steps], ["automation"])

    async def test_the_reader_steps_join_under_the_shared_cap(self):
        reader = SimpleNamespace(target_references=references(
            step(("label", "l1"), source_type="script", origin="script_reader", source_id="one"),
            step(("label", "l1"), source_type="script", origin="script_reader", source_id="two"),
            gaps={"target_templated": 1}, documents={"script_reader": 2}))
        with patch.object(dependency_provider, "MAX_TARGET_STEPS", 2):
            result, _, _ = await self.collect([step(("area", "a1"))], scripts=reader)
        self.assertEqual([(item.origin, item.source_id) for item in result.steps],
                         [("automation", "synthetic_a619"), ("script_reader", "one")])
        self.assertEqual(result.gaps, {"target_templated": 1, "target_reference_limit_exceeded": 1})
        self.assertEqual(result.documents, {"automation": 1, "script_reader": 2})
        alone, _, _ = await self.collect([step(("area", "a1"))], scripts=SimpleNamespace(target_references=None))
        self.assertNotIn("script_reader", alone.documents)

    async def test_the_build_runs_in_a_worker_thread(self):
        real = dependency_provider.run_bulk
        calls = []

        async def spy(function, *args, **kwargs):
            calls.append(function.__name__)
            return await real(function, *args, **kwargs)

        # HAMCP-801/804: the worker thread is the bounded bulk pool's.
        with patch.object(dependency_provider, "run_bulk", spy):
            await self.collect([step(("area", "a1"))])
        self.assertEqual(calls, ["build"])


def target_home(*actions):
    ha = Home(scenes=False, extra_registry=[
        {**registry_row(LIGHT), "device_id": SYNTHETIC_DEVICE_ID, "area_id": None, "labels": []}])
    ha.automations = {"automation.synthetic_a619": record("automation.synthetic_a619", {
        "id": "synthetic_a619", "alias": "Synthetic a619",
        "trigger": [{"platform": "state", "entity_id": "binary_sensor.synthetic_door"}],
        "action": list(actions),
    })}
    return ha


DEVICE_CALL = {"action": "light.turn_on", "target": {"device_id": SYNTHETIC_DEVICE_ID}}
LABEL_CALL = {"action": "light.turn_on", "target": {"label_id": "synthetic_downstairs"}}


class IndexBuildTests(unittest.IsolatedAsyncioTestCase):
    """The real index build over the synthetic transport."""

    async def test_the_side_field_is_built_and_kept_out_of_the_snapshot_findings(self):
        _, snapshot, _, _ = await build(target_home(DEVICE_CALL, LABEL_CALL), FakeReader({}))
        refs = snapshot.target_references
        self.assertEqual([item.selections for item in refs.steps],
                         [(("device", SYNTHETIC_DEVICE_ID),), (("label", "synthetic_downstairs"),)])
        self.assertEqual(set(refs.registries.values()), {"read"})
        self.assertNotIn("target_membership", json.dumps(
            [vars(item) for item in snapshot.findings], default=str))
        found = target_membership_findings(refs, [LIGHT, "light.synthetic_downstairs_one"])
        self.assertEqual(sorted((item.target_entity_id, item.relation) for item in found), [
            ("light.synthetic_downstairs_one", "target_label_member"),
            (LIGHT, "target_device_member"),
        ])

    async def test_a_home_with_no_target_step_reads_no_target_registry(self):
        _, _, _, websocket = await build(target_home(DEVICE_CALL), FakeReader({}))
        counts = dict(websocket.ha.ws_counts)
        _, without, _, websocket = await build(target_home(
            {"action": "light.turn_on", "target": {"entity_id": LIGHT}}), FakeReader({}))
        for command in dependency_provider._TARGET_REGISTRY_COMMANDS.values():
            with self.subTest(command=command):
                self.assertEqual(counts.get(command, 0) - websocket.ha.ws_counts.get(command, 0), 1)
        self.assertEqual(set(without.target_references.registries.values()) - {"read"}, {"not_read"})

    async def refreshed(self, target_references):
        index, _, _, _ = await build(target_home(DEVICE_CALL), FakeReader({}))
        inner = index.provider.scan

        async def scan():
            return replace(await inner(), target_references=target_references)

        index.provider.scan = scan
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            snapshot, _, _ = await index.get(refresh=True)
        return snapshot

    async def test_the_snapshot_fingerprint_ignores_the_side_field(self):
        stripped = await self.refreshed(None)
        other = await self.refreshed(references(step(("label", "synthetic_other"))))
        self.assertIsNone(stripped.target_references)
        self.assertEqual(other.target_references.steps[0].selections, (("label", "synthetic_other"),))
        self.assertEqual(stripped.fingerprint, other.fingerprint)

    def test_the_fingerprint_function_takes_no_target_input(self):
        self.assertEqual([], [name for name in inspect.signature(snapshot_fingerprint).parameters
                              if "target" in name])

    async def test_the_dashboard_row_against_a_real_dashboard_read(self):
        requested = {"automation", "dashboard"}
        # Only the auto-generated default: a complete read of no saved document.
        generated = FakeReader({}, listed=["lovelace"], failures={"lovelace": NO_SAVED_CONFIGURATION})
        _, empty, _, _ = await build(target_home(DEVICE_CALL), generated)
        _, unlisted, _, _ = await build(target_home(DEVICE_CALL), FakeReader({}))
        _, one, _, _ = await build(target_home(DEVICE_CALL), FakeReader({"lovelace": DEFAULT_DASHBOARD}))
        self.assertEqual(target_dashboard_documents(empty.global_sources), 0)
        self.assertIsNone(target_dashboard_documents(unlisted.global_sources))
        self.assertEqual(target_dashboard_documents(one.global_sources), 1)
        self.assertEqual(target_kinds_coverage(empty, requested, empty.global_sources).completeness, "complete")
        for snapshot in (unlisted, one):
            self.assertEqual(target_kinds_coverage(snapshot, requested, snapshot.global_sources).completeness,
                             "partial")
        self.assertEqual(target_kinds_coverage(one, {"automation"}, one.global_sources).completeness, "complete")


class ReaderVisibilityTests(unittest.TestCase):
    """Which steps a query may use: the reader's only while it is current."""

    def test_each_origin(self):
        reader_step = step(("area", "a1"), source_type="script", origin="script_reader", source_id="s1")
        shadowed = step(("area", "a1"), source_type="script", origin="yaml", source_id="s1")
        unshadowed = step(("area", "a1"), source_type="script", origin="yaml", source_id="s2")
        template = step(("area", "a1"), source_type="template", origin="yaml", source_id="t1")
        automation = step(("area", "a1"))
        current = target_step_visible(frozenset({"template"}), frozenset({"s1"}))
        self.assertEqual([current(item) for item in (reader_step, shadowed, unshadowed, template, automation)],
                         [True, False, True, False, True])
        withdrawn = target_step_visible(frozenset())
        self.assertEqual([withdrawn(item) for item in (reader_step, shadowed, unshadowed, template, automation)],
                         [False, True, True, True, True])
        # The reader shadows YAML scripts only, never a template of the same id.
        same_id_template = step(("area", "a1"), source_type="template", origin="yaml", source_id="s1")
        self.assertTrue(target_step_visible(frozenset(), frozenset({"s1"}))(same_id_template))
        # A current reader that analysed no script hides no YAML script.
        self.assertTrue(target_step_visible(frozenset(), frozenset())(shadowed))
        self.assertTrue(target_step_visible(frozenset(), frozenset())(reader_step))

    def test_the_reader_ids_follow_the_visible_view(self):
        self.assertIsNone(target_reader_ids(SimpleNamespace(script_diagnostics=None)))
        self.assertIsNone(target_reader_ids(SimpleNamespace()))

    def test_an_unavailable_reader_supplies_no_script(self):
        def snapshot(completeness):
            view = SimpleNamespace(coverage=SimpleNamespace(completeness=completeness),
                                   source_providers=(("s1", "p"), ("s2", "p")))
            return SimpleNamespace(script_diagnostics=SimpleNamespace(visible=lambda: view))

        self.assertEqual(index_module.target_reader_scripts(snapshot("complete")), 2)
        self.assertEqual(index_module.target_reader_scripts(snapshot("unavailable")), 0)


READER_SCRIPT = "synthetic_s619"
READER_TARGET = "light.synthetic_downstairs_one"


def reader_home(*keys):
    return SyntheticScriptHome([], [script(key, {"sequence": [LABEL_CALL]}) for key in keys or (READER_SCRIPT,)])


class ReaderScriptTests(unittest.IsolatedAsyncioTestCase):
    """Targets in the scripts the script reader supplies (J-B4)."""

    async def build(self, ha, *, active=True):
        provider, reader = provider_for(ha)
        reader.active = active
        index = DependencyIndex(provider)
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            await index.get(refresh=True)
        return index, reader

    async def analyze(self, index, **query):
        values = {"entity_id": READER_TARGET, "include_indirect": True, **query}
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            return (await EntityDependencyAnalysisService(index).analyze(**values)).data

    @staticmethod
    def members(data):
        return [(item["source_id"], item["relation"], item["configuration_path"])
                for item in data["findings"] if item["evidence_id"].startswith("tgt_")]

    async def test_the_script_diagnostics_carry_the_reader_steps_outside_their_fingerprint(self):
        index, _ = await self.build(reader_home())
        diagnostics = index.snapshot.script_diagnostics
        refs = diagnostics.target_references
        self.assertEqual([(item.origin, item.source_id, item.source_entity_id, item.selections) for item in refs.steps],
                         [("script_reader", READER_SCRIPT, f"script.{READER_SCRIPT}",
                           (("label", "synthetic_downstairs"),))])
        self.assertEqual(refs.documents, {"script_reader": 1})
        self.assertEqual(diagnostics, replace(diagnostics, target_references=None))
        self.assertEqual(diagnostics.fingerprint, replace(diagnostics, target_references=None).fingerprint)
        self.assertEqual(index.snapshot.target_references.steps, refs.steps)
        self.assertEqual(index.snapshot.target_references.documents["script_reader"], 1)

    async def test_the_reader_step_cap_is_a_named_gap(self):
        with patch.object(script_sources, "MAX_TARGET_STEPS", 1):
            index, _ = await self.build(reader_home("synthetic_s619a", "synthetic_s619b"))
        refs = index.snapshot.script_diagnostics.target_references
        self.assertEqual(len(refs.steps), 1)
        self.assertEqual(refs.gaps.get("target_reference_limit_exceeded"), 1)

    async def test_the_reader_keeps_the_walk_gaps(self):
        extract = script_sources.extract_target_steps

        def with_gap(*args, **kwargs):
            steps, gaps = extract(*args, **kwargs)
            return steps, {**gaps, "target_synthetic_gap": 1}

        with patch.object(script_sources, "extract_target_steps", side_effect=with_gap):
            index, _ = await self.build(reader_home())
        self.assertEqual(index.snapshot.script_diagnostics.target_references.gaps.get("target_synthetic_gap"), 1)
        self.assertEqual(index.snapshot.target_references.gaps.get("target_synthetic_gap"), 1)

    async def test_withheld_yaml_steps_lend_no_membership(self):
        index, _ = await self.build(reader_home())
        refs = index.snapshot.target_references
        label = ("label", "synthetic_downstairs")
        yaml_template = step(label, source_type="template", origin="yaml", source_id="synthetic_t619")
        automation = step(label, source_id="synthetic_a619")
        index.snapshot = replace(index.snapshot, target_references=build_target_references(
            refs.steps + (yaml_template, automation), documents=refs.documents, gaps=refs.gaps,
            registries=refs.registries, membership=refs.membership,
        ))
        # This harness has no global YAML sources: their steps stay withheld.
        self.assertEqual(sorted(item[0] for item in self.members(await self.analyze(index))),
                         sorted([READER_SCRIPT, "synthetic_a619"]))

    async def test_the_query_scope_reaches_the_membership(self):
        index, _ = await self.build(reader_home())
        with patch.object(dependency_service, "target_query_entities",
                          wraps=dependency_service.target_query_entities) as spy:
            await self.analyze(index, include_indirect=False, max_depth=2)
            await self.analyze(index, include_indirect=True, max_depth=3)
        self.assertEqual([(call.kwargs["include_indirect"], call.kwargs["max_depth"])
                          for call in spy.call_args_list], [(False, 2), (True, 3)])

    async def test_a_reader_script_target_is_a_dependency(self):
        index, _ = await self.build(reader_home())
        self.assertEqual(self.members(await self.analyze(index)),
                         [(READER_SCRIPT, "target_label_member", "$.sequence[0]")])

    async def test_a_withdrawn_reader_lends_its_targets_no_authority(self):
        index, reader = await self.build(reader_home())
        reader.active = False
        self.assertIsNone(target_reader_ids(index.snapshot))
        self.assertEqual(self.members(await self.analyze(index)), [])
        self.assertIsNone(index.snapshot.script_diagnostics.visible().target_references)

    async def test_a_withdrawn_reader_keeps_the_impact_row_partial(self):
        # R1-H1: impact never uses the reader's steps.  A withdrawn view names
        # no script, so the row counts the build's documents instead.
        index, reader = await self.build(reader_home())
        requested = {"automation", "script"}
        message = "Targets in the 1 scripts the script reader supplies are not read."
        current = target_kinds_coverage(index.snapshot, requested, GlobalSources())
        self.assertEqual(current.completeness, "partial")
        self.assertIn(message, current.warnings)
        reader.active = False
        self.assertIsNone(target_reader_ids(index.snapshot))
        self.assertEqual(index_module.target_reader_scripts(index.snapshot), 0)
        withdrawn = target_kinds_coverage(index.snapshot, requested, GlobalSources())
        self.assertEqual(withdrawn.completeness, "partial")
        self.assertTrue(withdrawn.required_for_assessment)
        self.assertFalse(withdrawn.assessment_complete)
        self.assertIn(message, withdrawn.warnings)
        # With scripts not requested, the reader's scripts are no reason.
        self.assertEqual(target_kinds_coverage(index.snapshot, {"automation"}, GlobalSources()).completeness,
                         "complete")

    async def test_with_no_reader_there_is_no_reader_step(self):
        index, _ = await self.build(reader_home(), active=False)
        self.assertEqual(index.snapshot.target_references.steps, ())
        self.assertNotIn("script_reader", index.snapshot.target_references.documents)

    async def test_the_cursor_is_bound_to_the_target_side_field(self):
        index, _ = await self.build(reader_home("synthetic_s619a", "synthetic_s619b"))
        first = await self.analyze(index, limit=1)
        cursor = first["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        second = await self.analyze(index, limit=1, cursor=cursor)
        self.assertEqual(len(self.members(first) + self.members(second)), 2)
        snapshot = index.snapshot
        refs = snapshot.target_references
        # A rebuild whose registries moved: same snapshot, new membership.
        index.snapshot = replace(snapshot, target_references=replace(refs, fingerprint="synthetic_moved"))
        self.assertEqual(index.snapshot.fingerprint, snapshot.fingerprint)
        with self.assertRaises(GovernanceError) as raised:
            await self.analyze(index, limit=1, cursor=cursor)
        # As for a changed script or global partition: the query identity moved.
        self.assertEqual(raised.exception.code, ErrorCode.INVALID_CURSOR)


class YamlStepTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_yaml_script_target_is_a_yaml_step(self):
        reader = yaml_base.BoundTests.Reader({"script": {"synthetic_y619": {"sequence": [
            {"action": "light.turn_on", "target": {"area_id": "synthetic_area"}}]}}})
        result = await yaml_sources.collect_yaml_sources(
            reader, [], registry_complete=True, secret=yaml_base.SECRET)
        self.assertEqual(
            [(item.origin, item.source_type, item.source_id, item.selections) for item in result.target_steps],
            [("yaml", "script", "synthetic_y619", (("area", "synthetic_area"),))])


class ImpactTests(unittest.IsolatedAsyncioTestCase):
    """change_impact_analysis: membership findings and the required row."""

    harness = impact_base.DirectProviderTests("snapshot")
    TARGET = impact_base.TARGET

    async def collect(self, refs, source_types):
        snapshot = replace(self.harness.snapshot(duplicate_count=0, dynamic=False), target_references=refs)
        provider = DirectHaImpactProvider(
            impact_base.DirectProviderTests.Index(snapshot),
            impact_base.DirectProviderTests.Rest(),
            impact_base.DirectProviderTests.WebSocket(),
        )
        return await provider.collect({
            "entity_id": self.TARGET, "operation": "remove_entity", "replacement_entity_id": None,
            "include_indirect": True, "max_depth": 2, "source_types": source_types,
            "detail_level": "evidence", "limit": 20, "refresh_index": False,
            "analysis_timestamp": "2026-07-14T12:00:00Z",
        })

    def refs(self, *steps):
        membership = TargetMembership(
            entities={self.TARGET: entity(area_id="synthetic_area")},
            areas={"synthetic_area": TargetAreaMember(None, ())})
        return references(*steps, membership=membership)

    @staticmethod
    def row(bundle):
        return next(item for item in bundle.coverage if item.source_type == "target_kinds")

    async def test_an_area_call_is_a_direct_dependency_and_the_row_is_complete(self):
        bundle = await self.collect(self.refs(step(("area", "synthetic_area"))), ["automation", "blueprint"])
        relations = [item.get("relation") for item in bundle.direct_dependencies]
        self.assertIn("target_area_member", relations)
        self.assertEqual(self.row(bundle).completeness, "complete")
        self.assertTrue(self.row(bundle).required_for_assessment)
        self.assertNotEqual(bundle.diagnostic_fingerprint, "")

    async def test_the_query_scope_reaches_the_membership(self):
        with patch.object(impact_provider, "target_query_entities",
                          wraps=impact_provider.target_query_entities) as spy:
            await self.collect(self.refs(step(("area", "synthetic_area"))), ["automation", "blueprint"])
        self.assertEqual([(call.kwargs["include_indirect"], call.kwargs["max_depth"])
                          for call in spy.call_args_list], [(True, 2)])

    async def test_with_dashboards_requested_and_no_dashboard_read_the_row_is_partial(self):
        bundle = await self.collect(self.refs(step(("area", "synthetic_area"))),
                                    ["automation", "blueprint", "dashboard"])
        self.assertEqual(self.row(bundle).completeness, "partial")
        self.assertIn("Dashboard card actions", " ".join(self.row(bundle).warnings))

    async def test_a_withheld_yaml_step_gives_no_finding(self):
        # With no global source diagnostics the YAML read is withheld.
        bundle = await self.collect(
            self.refs(step(("area", "synthetic_area"), source_type="template", origin="yaml")),
            ["automation", "blueprint", "template"])
        self.assertNotIn("target_area_member",
                         [item.get("relation") for item in bundle.direct_dependencies])


class IntegrityNoteTests(Harness):
    """configuration_integrity_analysis: a note, no finding, outside the evidence fingerprint."""

    async def bundle(self, *actions, **query):
        await self.setup_home(target_home(*actions), documents={})
        captured = []
        inner = self.provider.collect

        async def spy(value):
            captured.append(await inner(value))
            return captured[-1]

        self.provider.collect = spy
        reply = await self.integrity(**query)
        return reply, captured[-1]

    async def test_the_note_is_reported_and_not_required(self):
        reply, _ = await self.bundle(DEVICE_CALL, source_types=["automation"])
        note = rows(reply.data)["target_references"]
        self.assertEqual(note["completeness"], "complete")
        self.assertFalse(note["required_for_assessment"])
        self.assertEqual(note["items_examined"], 1)
        self.assertFalse([item for item in reply.data["findings"] if "target" in item["finding_type"]
                          and item["finding_type"] != "missing_entity_reference"])

    async def test_with_dashboards_requested_the_note_is_partial(self):
        reply, _ = await self.bundle(DEVICE_CALL)
        note = rows(reply.data)["target_references"]
        self.assertEqual(note["completeness"], "partial")
        self.assertIn("Dashboard card actions", " ".join(note["warnings"]))

    async def test_no_note_without_an_in_scope_step(self):
        reply, _ = await self.bundle({"action": "light.turn_on", "target": {"entity_id": LIGHT}},
                                     source_types=["automation"])
        self.assertNotIn("target_references", rows(reply.data))

    async def test_a_current_reader_script_is_counted_and_a_withdrawn_one_is_named(self):
        ha = target_home(DEVICE_CALL)
        ha.scripts = {f"script.{READER_SCRIPT}": script(READER_SCRIPT, {"sequence": [LABEL_CALL]})}
        await self.setup_home(ha, documents={})
        current = rows((await self.integrity(source_types=["automation", "script"])).data)["target_references"]
        self.assertEqual((current["completeness"], current["items_examined"]), ("complete", 2))
        self.script_reader.active = False
        withdrawn = rows((await self.integrity(source_types=["automation", "script"])).data)["target_references"]
        self.assertEqual((withdrawn["completeness"], withdrawn["items_examined"]), ("partial", 1))
        self.assertIn("Targets in the 1 scripts the script reader supplies", " ".join(withdrawn["warnings"]))

    async def test_the_note_is_outside_the_evidence_fingerprint(self):
        _, bundle = await self.bundle(DEVICE_CALL, source_types=["automation"])
        self.assertIn("target_references", [item.source_type for item in bundle.coverage])
        stripped = replace(bundle, coverage=[
            item for item in bundle.coverage if item.source_type != "target_references"])
        changed = replace(bundle, coverage=[
            replace(item, items_examined=99, completeness="partial")
            if item.source_type == "target_references" else item for item in bundle.coverage])
        self.assertEqual(bundle.evidence_fingerprint(), stripped.evidence_fingerprint())
        self.assertEqual(bundle.evidence_fingerprint(), changed.evidence_fingerprint())


REGISTRY_KINDS = ("device", "area", "floor", "label")


class SharedRegistryReadTests(unittest.IsolatedAsyncioTestCase):
    """Each registry command is sent at most once per build (architect ruling)."""

    async def test_both_paths_send_each_registry_command_once(self):
        # Device, area and floor are unknown to the entity registry, so the
        # effect display reads them first; the label is known there, so only
        # the target index asks for it.
        ha = _single_automation({
            "service": "light.turn_on",
            "target": {"entity_id": "light.synthetic_kitchen",
                       "area_id": "synthetic_living_room", "floor_id": "synthetic_ground",
                       "label_id": "synthetic_downstairs", "device_id": SYNTHETIC_DEVICE_ID},
        })
        scan = await provider_209(ha).scan()
        counts = scan.profile["request_count_by_operation"]
        for kind in REGISTRY_KINDS:
            sent = (counts.get(f"effect_display_{kind}_registry", 0)
                    + counts.get(f"target_{kind}_registry", 0))
            self.assertEqual(sent, 1, kind)
        for kind in ("device", "area", "floor"):
            self.assertEqual(counts[f"effect_display_{kind}_registry"], 1, kind)
            self.assertNotIn(f"target_{kind}_registry", counts)
            self.assertEqual(
                scan.profile["effect_display_registry"][kind]["registry_read"], "complete", kind)
        self.assertEqual(counts["target_label_registry"], 1)
        # Both consumers still project their own view of the shared rows.
        self.assertEqual(scan.target_references.registries, ALL_READ)
        self.assertIn("synthetic_living_room", scan.target_references.membership.areas)

    async def test_a_failed_read_is_shared_and_not_retried(self):
        socket = _Socket({"config/area_registry/list": RuntimeError("synthetic")})
        names = []

        async def request(name, call):
            names.append(name)
            return await call()

        reads = dependency_provider._RegistryReads(request, socket)
        display = await dependency_provider._read_effect_display_registry(
            request, SimpleNamespace(request=None), socket,
            metadata={}, entity_registry=[], entity_registry_complete=True,
            effect_targets=["action[0].target.area_id|area_id|a1"],
            registry_reads=reads,
        )
        result = await dependency_provider._collect_target_references(
            request, socket, steps=[step(("area", "a1"))], gaps={}, documents={},
            yaml_sources=None, entity_rows=[], entity_registry_complete=True,
            registry_reads=reads,
        )
        self.assertEqual(display.sources["area"]["registry_read"], "unavailable")
        self.assertEqual(result.registries["area"], "failed")
        self.assertEqual(socket.sent.count("config/area_registry/list"), 1)
        self.assertEqual(names.count("effect_display_area_registry"), 1)
        self.assertNotIn("target_area_registry", names)
        # Disclosed: the target_kinds row is partial and names the failed kind.
        row = target_kinds_coverage(
            SimpleNamespace(target_references=result, script_diagnostics=None),
            {"automation"}, GlobalSources(documents=0))
        self.assertEqual(row.completeness, "partial")
        self.assertIn("was not read (area failed)", " ".join(row.warnings))

    async def test_a_cancelled_read_records_nothing(self):
        socket = _Socket({"config/label_registry/list": [{"label_id": "l1"}]})
        gate = asyncio.Event()

        async def stalled(name, call):
            await gate.wait()

        reads = dependency_provider._RegistryReads(stalled, socket)
        task = asyncio.ensure_future(reads.read("label", "target_label_registry"))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        async def request(name, call):
            return await call()

        reads._request = request
        self.assertEqual(await reads.read("label", "target_label_registry"),
                         (True, [{"label_id": "l1"}]))
        self.assertEqual(socket.sent, ["config/label_registry/list"])

    def test_both_paths_name_the_same_commands(self):
        for kind in REGISTRY_KINDS:
            self.assertEqual(
                dependency_provider._EFFECT_DISPLAY_REGISTRY_COMMANDS[kind][0],
                dependency_provider._TARGET_REGISTRY_COMMANDS[kind], kind)


#: core.dependency_helper_planning as compiled at base c967048e (HAMCP-619
#: changes neither the profile nor the lease a build takes).
PLANNING_FINGERPRINT = (
    "sha256:4e981b75c8bf81ef24c3fa123827786ca57762db0d2e09108e499a5e8312efe9")


class PlanningProfileTests(unittest.TestCase):
    def test_the_planning_profile_is_unchanged(self):
        (profile,) = [item for item in CORE_CAPABILITY_PROFILES
                      if item.capability_id == "core.dependency_helper_planning"]
        self.assertEqual(profile.profile_id, "core_dependency_helper_planning_v1")
        self.assertEqual(profile.adapter_id, "compiled-core-dependency-helper-planning-v1")
        self.assertEqual(profile.required_checks, (
            "dependency_index_contract_exact",
            "template_semantics_exact",
            "effective_area_semantics_exact",
        ))
        self.assertEqual(profile.contract_fingerprint, PLANNING_FINGERPRINT)


_BASE = authority_base.DependencyBuildAuthorityTests


class TargetReadLeaseTests(unittest.IsolatedAsyncioTestCase):
    """The target registry reads ride the build's one planning lease.

    Uses the RC2-SR-1 harness: production gateway, tool, runtime, index,
    provider, Core coordinator and transport authorizers; only the network
    is synthetic.
    """

    asyncSetUp = _BASE.asyncSetUp
    asyncTearDown = _BASE.asyncTearDown
    assert_cleaned = _BASE.assert_cleaned
    request = _BASE.request
    restore_core_authority = _BASE.restore_core_authority
    unrelated_authority = _BASE.unrelated_authority

    def target_home(self):
        payloads = self.network.payloads
        payloads["/config/automation/config/synthetic"]["actions"].append({
            "action": "light.turn_on",
            "target": {"device_id": "synthetic_device_619", "area_id": "synthetic_area_619",
                       "floor_id": "synthetic_floor_619", "label_id": "synthetic_label_619"},
        })
        payloads.update({
            "/services": [],
            "config/device_registry/list": [{"id": "synthetic_device_619"}],
            "config/area_registry/list": [
                {"area_id": "synthetic_area_619", "floor_id": "synthetic_floor_619"}],
            "config/floor_registry/list": [{"floor_id": "synthetic_floor_619"}],
            "config/label_registry/list": [{"label_id": "synthetic_label_619"}],
        })

    async def test_the_target_reads_dispatch_under_the_one_planning_lease(self):
        self.target_home()
        result = await self.request()
        self.assertTrue(result["success"])
        commands = sorted(dependency_provider._TARGET_REGISTRY_COMMANDS.values())
        self.assertEqual(sorted(call for call in self.network.calls if call in commands),
                         commands)
        telemetry = self.network.telemetry[0]
        self.assertTrue(all(item is telemetry for item in self.network.telemetry))
        self.assertEqual(telemetry.tool_name, "dependency_index_build")
        # As at base: one lease for the tool route, one for the build.
        self.assertEqual([item.capability_ids for item in self.acquired],
                         [("core.dependency_helper_planning",)] * 2)
        self.assertEqual([item.tool_name for item, _ in self.contexts].count(
            "dependency_index_build"), 1)
        self.assertGreaterEqual(self.spies["revalidate"].call_count, len(self.network.calls) + 1)
        self.assertEqual(self.index.snapshot.target_references.registries, ALL_READ)
        self.assert_cleaned()
        await self.unrelated_authority()

    async def test_retirement_before_the_target_reads_refuses_them(self):
        self.target_home()
        self.network.after_read = lambda key: (
            self.core.request_reconciliation(connection_changed=True)
            if key == "/config/automation/config/synthetic" else None
        )
        result = await self.request()
        self.assertFalse(result["success"])
        self.assertFalse(any(call.endswith("_registry/list") and call != "config/entity_registry/list"
                             for call in self.network.calls))
        self.assertIsNone(self.index.snapshot)
        self.assert_cleaned()
        await self.unrelated_authority()


del _BASE  # borrowed, not collected here


if __name__ == "__main__":
    unittest.main()
